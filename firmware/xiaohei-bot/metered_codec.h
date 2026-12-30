#pragma once

#include <algorithm>
#include <cmath>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#include <esp_heap_caps.h>

#include "codecs/no_audio_codec.h"
#include "face_display.h"

// 1. 收音时先滤掉 120Hz 以下的低频晃动。这只麦克风的低频比人声大好几倍，
//    不滤会把声音顶到上限，叫不醒，也容易听错字。
//    还能再加一道（SetFilter），频率可调，0 = 不加。
// 2. 顺便挂一块“音量表”，用来在电脑上判断麦克风、喇叭的线通不通。
// 3. 放出去的声音量一下多响，屏幕上的嘴照着张。
class MeteredCodec : public NoAudioCodecSimplex {
public:
    using NoAudioCodecSimplex::NoAudioCodecSimplex;

    struct Meter {
        int samples;  // 收到多少个采样；0 = 没在收音
        int level;    // 平均音量
        int tone;     // 1000Hz 自检音最响时有多大
        int swing;    // 数据的最大最小差；0 = 数据线上什么都没有
    };

    // 取出上次以来的统计，并清零
    Meter Take() {
        std::lock_guard<std::mutex> lock(meter_mutex_);
        Meter m = {count_, count_ > 0 ? static_cast<int>(std::sqrt(energy_ / count_)) : 0,
                   static_cast<int>(tone_), count_ > 0 ? high_ - low_ : 0};
        count_ = 0;
        energy_ = tone_ = 0;
        low_ = INT16_MAX;
        high_ = INT16_MIN;
        return m;
    }

    void SetFilter(int hz) {
        std::lock_guard<std::mutex> lock(meter_mutex_);
        second_ = hz > 0;
        if (!second_) {
            return;
        }
        float w = 2 * static_cast<float>(M_PI) * hz / 16000, c = std::cos(w);
        float alpha = std::sin(w) / std::sqrt(2.0f), a0 = 1 + alpha;
        b0_ = (1 + c) / 2 / a0;
        a1_ = -2 * c / a0;
        a2_ = (1 - alpha) / a0;
        w1_ = w2_ = 0;
    }

    // 测唤醒用：把一段 16000Hz 的声音叠进麦克风信号，喇叭不响
    void Inject(const std::string& pcm) {
        std::lock_guard<std::mutex> lock(meter_mutex_);
        inject_.resize(pcm.size() / sizeof(int16_t));
        std::memcpy(inject_.data(), pcm.data(), inject_.size() * sizeof(int16_t));
        injected_ = 0;
    }

    // 查杂音用：录几秒没处理过的声音，录满后由 TakeRecording 取走
    void Record(int seconds) {
        std::lock_guard<std::mutex> lock(meter_mutex_);
        if (record_ != nullptr) {
            return;
        }
        record_size_ = 16000 * std::clamp(seconds, 1, 10);
        record_ = static_cast<int32_t*>(
            heap_caps_malloc(record_size_ * sizeof(int32_t), MALLOC_CAP_SPIRAM));
        recorded_ = 0;
    }

    std::string TakeRecording() {
        std::lock_guard<std::mutex> lock(meter_mutex_);
        std::string out;
        if (record_ != nullptr && recorded_ == record_size_) {
            out.assign(reinterpret_cast<char*>(record_), recorded_ * sizeof(int32_t));
            heap_caps_free(record_);
            record_ = nullptr;
        }
        return out;
    }

private:
    static constexpr int kWindow = 1600;                 // 0.1 秒
    static constexpr float kToneCoeff = 1.8477590650f;   // 2cos(2π·1000/16000)

    // 二阶高通，120Hz，采样率 16000
    static constexpr float kB0 = 0.9672273f, kB1 = -1.9344546f, kA1 = -1.9333803f, kA2 = 0.9355288f;

    int Write(const int16_t* data, int samples) override {
        int64_t sum = 0;
        for (int i = 0; i < samples; i++) {
            sum += std::abs(static_cast<int>(data[i]));
        }
        FaceDisplay::voice = samples > 0 ? static_cast<int>(sum / samples) : 0;
        return NoAudioCodecSimplex::Write(data, samples);
    }

    int Read(int16_t* dest, int samples) override {
        raw_.resize(samples);
        size_t bytes = 0;
        if (i2s_channel_read(rx_handle_, raw_.data(), samples * sizeof(int32_t), &bytes, 200) != ESP_OK) {
            return 0;
        }
        int n = bytes / sizeof(int32_t);
        std::lock_guard<std::mutex> lock(meter_mutex_);
        for (int i = 0; record_ != nullptr && i < n && recorded_ < record_size_; i++) {
            record_[recorded_++] = raw_[i];
        }
        for (int i = 0; i < n; i++) {
            float x = static_cast<float>(raw_[i]) / 4096;  // 和上游一样的放大倍数
            if (injected_ < inject_.size()) {
                x += inject_[injected_++];
            }
            float y = kB0 * x + z1_;
            z1_ = kB1 * x - kA1 * y + z2_;
            z2_ = kB0 * x - kA2 * y;
            if (second_) {
                float v = b0_ * y + w1_;
                w1_ = -2 * b0_ * y - a1_ * v + w2_;
                w2_ = b0_ * y - a2_ * v;
                y = v;
            }
            y = std::clamp(y, -32767.0f, 32767.0f);
            dest[i] = static_cast<int16_t>(y);
            energy_ += y * y;
            float s0 = y + kToneCoeff * s1_ - s2_;
            s2_ = s1_;
            s1_ = s0;
            if (++in_window_ == kWindow) {
                float power = s1_ * s1_ + s2_ * s2_ - kToneCoeff * s1_ * s2_;
                tone_ = std::max(tone_, 2 * std::sqrt(std::max(power, 0.0f)) / kWindow);
                in_window_ = 0;
                s1_ = s2_ = 0;
            }
            low_ = std::min<int>(low_, dest[i]);
            high_ = std::max<int>(high_, dest[i]);
        }
        count_ += std::max(n, 0);
        return n;
    }

    std::mutex meter_mutex_;
    int count_ = 0, in_window_ = 0, low_ = INT16_MAX, high_ = INT16_MIN;
    double energy_ = 0;
    float tone_ = 0, z1_ = 0, z2_ = 0, s1_ = 0, s2_ = 0;
    bool second_ = false;
    float b0_ = 1, a1_ = 0, a2_ = 0, w1_ = 0, w2_ = 0;
    std::vector<int16_t> inject_;
    size_t injected_ = 0;
    std::vector<int32_t> raw_;
    int32_t* record_ = nullptr;
    int recorded_ = 0, record_size_ = 0;
};
