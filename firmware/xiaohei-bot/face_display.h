#ifndef XIAOHEI_FACE_DISPLAY_H_
#define XIAOHEI_FACE_DISPLAY_H_

#include <atomic>
#include <cstdint>
#include <string>

#include "display/oled_display.h"
#include "face_art.h"

// 整块屏幕当脸，长什么样在 face_art.h。这里管什么时候眨眼、看哪儿、张嘴。
// 开机、配网时让位给原来的文字界面；写字、画画、倒计时时临时盖住脸，待机的时钟一说话就让开。
class FaceDisplay : public OledDisplay {
public:
    using OledDisplay::OledDisplay;

    void SetupUI() override;
    bool SetEmotion(const char* emotion) override;

    // 128x64 单色图，每行 16 字节，高位在左，1 表示点亮
    bool ShowBitmap(const std::string& base64, int seconds);
    void ClearBitmap();
    void StartCountdown(int seconds);
    face::Mood Showing() const { return look_.mood; }

    static inline std::atomic<int> voice{0};  // 喇叭刚放的那一小段有多响，metered_codec.h 填
    bool (*lost)() = nullptr;                 // 跟大脑断线了没有

private:
    lv_obj_t* face_ = nullptr;
    std::atomic<face::Mood> mood_{face::Mood::kNeutral};  // 想要的表情；look_.mood 是正画着的

    // 下面这些只在持有显示锁时访问（LVGL 任务里天然持有）
    face::Look look_;
    face::Bits next_{}, shown_{}, bitmap_{};
    int64_t mood_since_us_ = 0;
    int64_t next_blink_us_ = 0;
    int64_t next_gaze_us_ = 0;
    int64_t bitmap_at_us_ = 0;
    int64_t bitmap_until_us_ = 0;
    int64_t sound_us_ = 0;      // 这一轮回话最近一次出声是什么时候；0 是还没出过声
    int64_t left_idle_us_ = 0;  // 什么时候开始听、说的；0 是待机
    bool bitmap_idle_ = false;  // 是待机时送来的
    int64_t countdown_end_us_ = 0;
    int countdown_shown_ = -1;

    void Tick();
    void Draw(lv_layer_t* layer);
    void DrawBits(lv_layer_t* layer, const face::Bits& bits);
    void DrawCountdown(lv_layer_t* layer);
};

#endif  // XIAOHEI_FACE_DISPLAY_H_
