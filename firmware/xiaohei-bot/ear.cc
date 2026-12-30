#include "ear.h"

#if !__has_include("ear_model.h")
// 未提供本地训练的模型时，使用固件的常规命令词识别。
std::atomic<int> xiaohei_ear{0};
std::atomic<int> xiaohei_ear_bar{90};
std::atomic<int> xiaohei_ear_keep{0};
std::atomic<int> xiaohei_ear_twice{60};
Ear& Ear::Get() { static Ear ear; return ear; }
bool Ear::Ready() { return false; }
int Ear::Feed(const int16_t*, size_t, bool, bool) { return 0; }
EarClip Ear::TakeClip() { return {}; }
#else

#include <algorithm>
#include <cmath>
#include <cstring>

#include <frontend.h>
#include <frontend_util.h>
#include <tensorflow/lite/micro/c/common.h>
#include <tensorflow/lite/micro/micro_allocator.h>
#include <tensorflow/lite/micro/micro_interpreter.h>
#include <tensorflow/lite/micro/micro_mutable_op_resolver.h>
#include <tensorflow/lite/micro/micro_resource_variable.h>
#include <tensorflow/lite/micro/schema/schema_generated.h>

#include "ear_model.h"
#if __has_include("ear_quiet.h")
#include "ear_quiet.h"
#else
static constexpr int16_t kEarQuiet[12000] = {};
#endif

#ifdef ESP_PLATFORM
#include <esp_heap_caps.h>
#include <esp_log.h>
#include <esp_timer.h>
#define TAG "Ear"
static void* Big(size_t n) { return heap_caps_aligned_alloc(16, n, MALLOC_CAP_SPIRAM); }
static int64_t NowUs() { return esp_timer_get_time(); }
#else  // 在 Mac 上考同一份代码时用，见 wake/试固件.sh
#include <chrono>
#include <cstdio>
#include <cstdlib>
#define ESP_LOGE(tag, ...) (fprintf(stderr, __VA_ARGS__), fputc('\n', stderr))
#define ESP_LOGI(tag, ...) ESP_LOGE(tag, __VA_ARGS__)
static void* Big(size_t n) { return aligned_alloc(16, (n + 15) / 16 * 16); }
static int64_t NowUs() {
    return std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
#endif

std::atomic<int> xiaohei_ear{0};
std::atomic<int> xiaohei_ear_bar{90};
std::atomic<int> xiaohei_ear_keep{0};
std::atomic<int> xiaohei_ear_twice{60};

namespace {
constexpr int kRate = 16000;
constexpr int kTick = 480;                  // 30 毫秒的采样数
constexpr int kSound = kRate * 8;           // 留最近 8 秒
constexpr int kTicks = kSound / kTick;
constexpr int kClip = kRate * 2;            // 每次存 2 秒
constexpr size_t kMaxClips = 4;             // 没传走的最多攒几段
constexpr int kDeaf = 30;                   // 刚开始听的 0.9 秒不算数，模型还没听够
constexpr int kAgain = 33;                  // 听见后 1 秒内不重复算
constexpr int kRetry = 20;                  // 再听挡下来的，0.6 秒后就能再认：敲完门紧接着喊的别漏了
constexpr int kNear = 30;                   // 过了几成算“有点像”
constexpr int kNearEvery = 667;             // “有点像”的 20 秒最多存一段
constexpr int kQuiet = sizeof(kEarQuiet) / sizeof(kEarQuiet[0]);  // 再听之前垫的底噪
constexpr size_t kArena = 64 * 1024;
constexpr size_t kVariables = 8;            // 模型里有 6 个存中间结果的变量

FrontendState front, front_again;           // 一直听着的，和“再听一遍”用的
tflite::MicroMutableOpResolver<13> ops;
tflite::MicroInterpreter* model = nullptr;
tflite::MicroResourceVariables* variables = nullptr;

// 喂一段声音，吃掉多少就往前挪多少。攒够 3 行特征返回 true，该跑一次模型了
bool Hear(FrontendState* state, const int16_t*& pcm, size_t& samples, int8_t* rows, int& row) {
    size_t read = 0;
    FrontendOutput out = FrontendProcessSamples(state, pcm, samples, &read);
    pcm += read;
    samples -= read;
    if (out.size != 40) {
        return false;
    }
    const float scale = 0.0390625f / model->input(0)->params.scale;
    const int zero = model->input(0)->params.zero_point;
    for (int i = 0; i < 40; i++) {  // 往零的方向取整，和训练时的 astype 一样
        rows[row * 40 + i] = static_cast<int8_t>(std::clamp(static_cast<int>(out.values[i] * scale + zero), -128, 127));
    }
    row = (row + 1) % 3;
    return row == 0;
}

// 跑一次模型，返回最近 5 次的平均分（几成），没跑成返回 -1。nth：这是第几次
int Guess(const int8_t* rows, uint8_t* probs, int64_t nth) {
    std::memcpy(model->input(0)->data.int8, rows, 3 * 40);
    if (model->Invoke() != kTfLiteOk) {
        return -1;
    }
    probs[nth % 5] = model->output(0)->data.uint8[0];
    int sum = 0;
    for (int i = 0; i < 5; i++) {
        sum += probs[i];
    }
    return sum * 100 / (5 * 255);
}
}  // namespace

Ear& Ear::Get() {
    static Ear ear;
    return ear;
}

bool Ear::Ready() {
    if (state_ != 0) {
        return state_ > 0;
    }
    state_ = -1;

    // 这些数要和训练时用的一样（pymicro-features 里写死的那套）
    FrontendConfig config = {};
    config.window.size_ms = 30;
    config.window.step_size_ms = 10;
    config.filterbank.num_channels = 40;
    config.filterbank.lower_band_limit = 125.0f;
    config.filterbank.upper_band_limit = 7500.0f;
    config.noise_reduction.smoothing_bits = 10;
    config.noise_reduction.even_smoothing = 0.025f;
    config.noise_reduction.odd_smoothing = 0.06f;
    config.noise_reduction.min_signal_remaining = 0.05f;
    config.pcan_gain_control.enable_pcan = 1;
    config.pcan_gain_control.strength = 0.95f;
    config.pcan_gain_control.offset = 80.0f;
    config.pcan_gain_control.gain_bits = 21;
    config.log_scale.enable_log = 1;
    config.log_scale.scale_shift = 6;
    if (!FrontendPopulateState(&config, &front, kRate) || !FrontendPopulateState(&config, &front_again, kRate)) {
        ESP_LOGE(TAG, "Frontend failed");
        return false;
    }

    auto* arena = static_cast<uint8_t*>(Big(kArena));
    auto* variable_arena = static_cast<uint8_t*>(Big(1024));
    sound_ = static_cast<int16_t*>(Big(kSound * sizeof(int16_t)));
    if (arena == nullptr || variable_arena == nullptr || sound_ == nullptr) {
        ESP_LOGE(TAG, "Out of memory");
        return false;
    }
    std::memset(sound_, 0, kSound * sizeof(int16_t));
    loud_.assign(kTicks, 0);
    like_.assign(kTicks, 0);

    ops.AddCallOnce();
    ops.AddVarHandle();
    ops.AddReadVariable();
    ops.AddAssignVariable();
    ops.AddConcatenation();
    ops.AddConv2D();
    ops.AddDepthwiseConv2D();
    ops.AddFullyConnected();
    ops.AddLogistic();
    ops.AddQuantize();
    ops.AddReshape();
    ops.AddSplitV();
    ops.AddStridedSlice();
    variables = tflite::MicroResourceVariables::Create(tflite::MicroAllocator::Create(variable_arena, 1024), kVariables);
    static tflite::MicroInterpreter interpreter(tflite::GetModel(kEarModel), ops, arena, kArena, variables);
    if (interpreter.AllocateTensors() != kTfLiteOk) {
        ESP_LOGE(TAG, "Model does not fit");
        return false;
    }
    TfLiteTensor* in = interpreter.input(0);
    if (in->type != kTfLiteInt8 || in->bytes != sizeof(rows_) || interpreter.output(0)->type != kTfLiteUInt8) {
        ESP_LOGE(TAG, "Unexpected model shape");
        return false;
    }
    model = &interpreter;
    arena_used_ = static_cast<int>(interpreter.arena_used_bytes());
    ESP_LOGI(TAG, "Ready, arena %d bytes", arena_used_.load());
    state_ = 1;
    return true;
}

int Ear::Feed(const int16_t* pcm, size_t samples, bool keep, bool twice) {
    if (state_ != 1) {
        return 0;
    }
    if (forget_.exchange(false)) {
        variables->ResetAll();
        std::memset(probs_, 0, sizeof(probs_));
        row_ = 0;
        warm_top_ = 0;
        fresh_ = tick_;
        fresh_at_ = written_;
    }
    int heard = 0;
    while (samples > 0) {
        const int16_t* from = pcm;
        const bool full = Hear(&front, pcm, samples, rows_, row_);
        energy_n_ += pcm - from;
        for (; from < pcm; from++) {
            sound_[written_++ % kSound] = *from;
            energy_ += static_cast<double>(*from) * *from;
        }
        if (full) {
            heard = std::max(heard, Tick(keep, twice));
        }
    }
    return heard;
}

int Ear::Tick(bool keep, bool twice) {
    int64_t start = NowUs();
    const int score = Guess(rows_, probs_, tick_);
    if (score < 0) {
        return 0;
    }
    int us = static_cast<int>(NowUs() - start);
    cost_us_ = cost_us_ == 0 ? us : (cost_us_ * 31 + us) / 32;

    loud_[tick_ % kTicks] = static_cast<uint16_t>(energy_n_ > 0 ? std::sqrt(energy_ / energy_n_) : 0);
    like_[tick_ % kTicks] = static_cast<uint8_t>(score);
    energy_ = 0;
    energy_n_ = 0;
    tick_++;
    if (tick_ - fresh_ <= kDeaf) {
        return 0;
    }

    top_ = std::max(top_.load(), score);
    const int bar = xiaohei_ear_bar;
    if (score >= bar && tick_ - hit_ > kAgain) {
        hit_ = tick_;
        warm_top_ = 0;
        if (const int bar2 = twice ? xiaohei_ear_twice.load() : 0; bar2 > 0 && Again() < bar2) {
            blocked_++;
            hit_ -= kAgain - kRetry;
            if (keep) {
                Keep("near", score, tick_);  // 分数过了线的 near，就是这样挡下来的
            }
            return 0;
        }
        if (keep) {
            KeepMissed();
            Keep("hit", score, tick_);
        }
        return score;
    }
    if (tick_ - hit_ <= kAgain) {
        return 0;
    }
    if (score >= kNear) {
        warm_top_ = std::max(warm_top_, score);
        warm_ = tick_;
    } else if (warm_top_ > 0 && tick_ - warm_ > 10) {  // 像了一下又过去了，始终没过线
        if (keep && tick_ - kept_ > kNearEvery) {
            kept_ = tick_;
            Keep("near", warm_top_, tick_);
        }
        warm_top_ = 0;
    }
    return 0;
}

// 过线了先不应：都忘掉，垫一小段安静的底噪，把最后两秒从头再听一遍，返回最像的时候有几成。
// 真喊的再听还是高分；敲门、碰桌子只在当时那一下像，再听就掉下来了（怎么考的见 wake/复听.py）。约 0.3 秒
int Ear::Again() {
    int8_t rows[3 * 40] = {};
    uint8_t probs[5] = {};
    int row = 0, nth = 0, top = 0;
    variables->ResetAll();
    FrontendReset(&front_again);
    auto feed = [&](const int16_t* pcm, size_t samples) {
        while (samples > 0) {
            if (Hear(&front_again, pcm, samples, rows, row)) {
                int score = Guess(rows, probs, nth++);
                top = nth > kDeaf ? std::max(top, score) : 0;
            }
        }
    };
    int64_t begin = std::max(written_ - kClip, fresh_at_);
    begin += (kQuiet + written_ - begin - 320) % kTick;  // 总长凑成 30 毫秒的整数倍（第一次要多 20 毫秒），最后一次正好落在这会儿
    feed(kEarQuiet, kQuiet);
    const int64_t wrap = std::min(written_, (begin / kSound + 1) * kSound);  // 存的地方是转圈的，可能断成两截
    feed(sound_ + begin % kSound, wrap - begin);
    feed(sound_, written_ - wrap);
    return top;
}

// 把到 end_tick 为止的两秒存下来，等空了传给电脑
void Ear::Keep(const char* kind, int score, int64_t end_tick) {
    int64_t end = std::min(written_, written_ - (tick_ - end_tick) * kTick);
    int64_t begin = std::max<int64_t>({end - kClip, written_ - kSound, 0});
    if (end - begin < kRate / 2) {
        return;
    }
    EarClip clip;
    clip.kind = kind;
    clip.score = score;
    clip.pcm.resize((end - begin) * sizeof(int16_t));
    auto* to = reinterpret_cast<int16_t*>(clip.pcm.data());
    for (int64_t i = begin; i < end; i++) {
        *to++ = sound_[i % kSound];
    }
    std::lock_guard<std::mutex> lock(clips_mutex_);
    if (clips_.size() >= kMaxClips) {
        clips_.erase(clips_.begin());
    }
    clips_.push_back(std::move(clip));
}

// 听见这一声时回头看：前几秒里有没有一声长短像喊名字、却一点没认出来的，多半是漏掉的那声
void Ear::KeepMissed() {
    int64_t now = tick_, from = std::max({fresh_ + 10, now - kTicks + 40, hit_ == now ? int64_t{0} : hit_});
    int64_t to = now - 50;  // 离这一声至少 1.5 秒
    if (to - from < 20) {
        return;
    }
    std::vector<uint16_t> sorted;
    for (int64_t t = from; t < now; t++) {
        sorted.push_back(loud_[t % kTicks]);
    }
    std::nth_element(sorted.begin(), sorted.begin() + sorted.size() / 5, sorted.end());
    const int line = std::max<int>(sorted[sorted.size() / 5] * 3, 150);
    int64_t begin = -1, last = -1, found = -1;
    for (int64_t t = from; t <= to; t++) {
        if (t < to && loud_[t % kTicks] > line) {
            begin = begin < 0 ? t : begin;
            last = t;
        } else if (begin >= 0 && (t - last > 4 || t == to)) {  // 断开 0.12 秒以上才算完
            int64_t length = last - begin + 1;
            if (length >= 5 && length <= 30 && t < to) {
                int top = 0;
                for (int64_t i = begin; i < std::min(last + 15, now); i++) {
                    top = std::max<int>(top, like_[i % kTicks]);
                }
                if (top < kNear) {
                    found = last;
                }
            }
            begin = -1;
        }
    }
    if (found >= 0) {
        Keep("missed", 0, std::min(found + 15, now));
    }
}

EarClip Ear::TakeClip() {
    std::lock_guard<std::mutex> lock(clips_mutex_);
    if (clips_.empty()) {
        return {};
    }
    EarClip clip = std::move(clips_.front());
    clips_.erase(clips_.begin());
    return clip;
}

#endif
