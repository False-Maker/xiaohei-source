#include "face_display.h"

#include <esp_log.h>
#include <esp_random.h>
#include <esp_timer.h>
#include <mbedtls/base64.h>

#include <algorithm>
#include <cstdlib>
#include <cstring>

#include "application.h"

#define TAG "FaceDisplay"

namespace {
constexpr int64_t kSecond = 1000000;
constexpr int64_t kThinkAfter = 2500000;  // 说到一半停了这么久，就是在想、在查
int Random(int low, int high) { return low + static_cast<int>(esp_random() % (high - low + 1)); }

// 上游单色界面是“白底黑字”，黑色对应点亮的像素
lv_color_t On() { return lv_color_black(); }
lv_color_t Off() { return lv_color_white(); }

void Box(lv_layer_t* layer, int x, int y, int w, int h, int radius, lv_color_t color) {
    if (w <= 0 || h <= 0) {
        return;
    }
    lv_draw_rect_dsc_t dsc;
    lv_draw_rect_dsc_init(&dsc);
    dsc.bg_color = color;
    dsc.bg_opa = LV_OPA_COVER;
    dsc.radius = radius;
    lv_area_t area = {x, y, x + w - 1, y + h - 1};
    lv_draw_rect(layer, &dsc, &area);
}

// 七段数字，22x40
void Digit(lv_layer_t* layer, int x, int y, int value) {
    static constexpr uint8_t kSegments[10] = {0x3F, 0x06, 0x5B, 0x4F, 0x66,
                                              0x6D, 0x7D, 0x07, 0x7F, 0x6F};
    constexpr int w = 22, h = 40, t = 5;
    uint8_t s = kSegments[value % 10];
    if (s & 0x01) Box(layer, x, y, w, t, 1, On());
    if (s & 0x02) Box(layer, x + w - t, y, t, h / 2, 1, On());
    if (s & 0x04) Box(layer, x + w - t, y + h / 2, t, h / 2, 1, On());
    if (s & 0x08) Box(layer, x, y + h - t, w, t, 1, On());
    if (s & 0x10) Box(layer, x, y + h / 2, t, h / 2, 1, On());
    if (s & 0x20) Box(layer, x, y, t, h / 2, 1, On());
    if (s & 0x40) Box(layer, x, y + (h - t) / 2, w, t, 1, On());
}
}  // namespace

void FaceDisplay::SetupUI() {
    OledDisplay::SetupUI();
    DisplayLockGuard lock(this);
    face_ = lv_obj_create(lv_screen_active());
    lv_obj_remove_style_all(face_);
    lv_obj_set_size(face_, LV_HOR_RES, LV_VER_RES);
    lv_obj_set_pos(face_, 0, 0);
    lv_obj_add_flag(face_, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_event_cb(
        face_,
        [](lv_event_t* e) {
            static_cast<FaceDisplay*>(lv_event_get_user_data(e))->Draw(lv_event_get_layer(e));
        },
        LV_EVENT_DRAW_MAIN, this);
    lv_timer_create(
        [](lv_timer_t* timer) {
            static_cast<FaceDisplay*>(lv_timer_get_user_data(timer))->Tick();
        },
        60, this);
}

bool FaceDisplay::SetEmotion(const char* emotion) {
    static constexpr struct {
        const char* name;
        face::Mood mood;
    } kMoods[] = {
        {"neutral", face::Mood::kNeutral},         {"happy", face::Mood::kHappy},
        {"laughing", face::Mood::kLaughing},       {"funny", face::Mood::kLaughing},
        {"sad", face::Mood::kSad},                 {"crying", face::Mood::kCrying},
        {"angry", face::Mood::kAngry},             {"surprised", face::Mood::kSurprised},
        {"shocked", face::Mood::kSurprised},       {"loving", face::Mood::kLoving},
        {"kissy", face::Mood::kLoving},            {"embarrassed", face::Mood::kEmbarrassed},
        {"thinking", face::Mood::kThinking},       {"winking", face::Mood::kWinking},
        {"cool", face::Mood::kCool},               {"confident", face::Mood::kCool},
        {"sleepy", face::Mood::kSleepy},           {"relaxed", face::Mood::kHappy},
        {"confused", face::Mood::kConfused},       {"silly", face::Mood::kWinking},
    };
    if (emotion == nullptr) {
        return false;
    }
    for (const auto& item : kMoods) {
        if (strcmp(item.name, emotion) == 0) {
            mood_ = item.mood;
            break;
        }
    }
    // 原来的界面也同步，开机和配网时还要用
    return OledDisplay::SetEmotion(emotion);
}

bool FaceDisplay::ShowBitmap(const std::string& base64, int seconds) {
    face::Bits data;
    size_t length = 0;
    int error = mbedtls_base64_decode(data.data(), data.size(), &length,
                                      reinterpret_cast<const unsigned char*>(base64.data()),
                                      base64.size());
    if (error != 0 || length != data.size()) {
        ESP_LOGW(TAG, "Bad bitmap: error=%d length=%u", error, static_cast<unsigned>(length));
        return false;
    }
    DisplayLockGuard lock(this);
    bitmap_ = data;
    bitmap_at_us_ = esp_timer_get_time();
    bitmap_until_us_ = bitmap_at_us_ + std::clamp(seconds, 1, 120) * kSecond;
    bitmap_idle_ = Application::GetInstance().GetDeviceState() == kDeviceStateIdle;
    if (face_ != nullptr) {
        lv_obj_invalidate(face_);
    }
    return true;
}

void FaceDisplay::ClearBitmap() {
    DisplayLockGuard lock(this);
    bitmap_until_us_ = std::min(bitmap_until_us_, esp_timer_get_time());  // 下一拍就换回脸
}

void FaceDisplay::StartCountdown(int seconds) {
    DisplayLockGuard lock(this);
    countdown_end_us_ = seconds > 0 ? esp_timer_get_time() + seconds * kSecond : 0;
    countdown_shown_ = -1;
}

// 每 60 毫秒一次，在 LVGL 任务里跑。只有画面变了才重画。
void FaceDisplay::Tick() {
    DeviceState state = Application::GetInstance().GetDeviceState();
    bool show = state == kDeviceStateIdle || state == kDeviceStateConnecting ||
                state == kDeviceStateListening || state == kDeviceStateSpeaking ||
                state == kDeviceStateNotifying;
    if (show == lv_obj_has_flag(face_, LV_OBJ_FLAG_HIDDEN)) {
        if (show) {
            lv_obj_remove_flag(face_, LV_OBJ_FLAG_HIDDEN);
            lv_obj_move_foreground(face_);
        } else {
            lv_obj_add_flag(face_, LV_OBJ_FLAG_HIDDEN);
        }
    }
    if (!show) {
        return;
    }

    int64_t now = esp_timer_get_time();
    bool dirty = false;
    if (state == kDeviceStateIdle) {
        left_idle_us_ = 0;
    } else if (left_idle_us_ == 0) {
        left_idle_us_ = now;
    }

    // 该摆哪张脸：听完了还没开口、说到一半去查东西，是思考；断了线是难过；别的听大脑的
    face::Mood want = mood_;
    int level = voice.exchange(0);
    if (state == kDeviceStateSpeaking) {
        if (level > 200) {
            sound_us_ = now;
        }
        if (sound_us_ == 0 ? want == face::Mood::kNeutral : now - sound_us_ > kThinkAfter) {
            want = face::Mood::kThinking;
        }
    } else {
        sound_us_ = 0;
        if (state == kDeviceStateIdle && lost != nullptr && lost()) {
            want = face::Mood::kSad;
        }
    }
    look_.listening = state == kDeviceStateConnecting || state == kDeviceStateListening;

    if (bitmap_until_us_ != 0) {
        // 待机时送来的（时钟、工作状态）一开始听、说话就让位给脸；跟这句提醒一起刚到的留着
        bool give_way = bitmap_idle_ && state != kDeviceStateIdle &&
                        (state != kDeviceStateNotifying || left_idle_us_ - bitmap_at_us_ > kSecond);
        if (now < bitmap_until_us_ && !give_way) {
            return;
        }
        bitmap_until_us_ = 0;
        dirty = true;
    }
    if (countdown_end_us_ != 0) {
        int left = static_cast<int>((countdown_end_us_ - now + kSecond - 1) / kSecond);
        if (left <= 0) {
            countdown_end_us_ = 0;
            dirty = true;
        } else {
            if (dirty || left != countdown_shown_) {
                countdown_shown_ = left;
                lv_obj_invalidate(face_);
            }
            return;
        }
    }

    // 眨眼：每 2 到 6 秒一次，合上再睁开；换表情也趁合上那一下换
    if (want != look_.mood && now < next_blink_us_) {
        next_blink_us_ = now;
    }
    look_.lid = 1;
    if (now >= next_blink_us_) {
        int64_t t = (now - next_blink_us_) / 1000;
        if (t >= 120 && want != look_.mood) {
            look_.mood = want;
            mood_since_us_ = now;
        }
        if (t > 240) {
            next_blink_us_ = now + Random(2000, 6000) * 1000LL;
        } else {
            look_.lid = std::abs(t - 120) / 120.0f;
        }
    }
    // 东张西望；听你说话时看着你
    if (state == kDeviceStateListening) {
        look_.gaze_x = look_.gaze_y = 0;
    } else if (now >= next_gaze_us_) {
        next_gaze_us_ = now + Random(1500, 5000) * 1000LL;
        look_.gaze_x = Random(-4, 4);
        look_.gaze_y = Random(-3, 3);
    }
    // 嘴跟着喇叭里的声音走，停顿时自己合上
    float loud = 0;
    if (state == kDeviceStateSpeaking || state == kDeviceStateNotifying) {
        loud = std::clamp((level - 200) / 3000.0f, 0.0f, 1.0f);
    }
    look_.talk = std::max(loud, look_.talk * 0.5f);
    if (look_.talk < 0.05f) {
        look_.talk = 0;
    }
    look_.ms = static_cast<int>((now - mood_since_us_) / 1000);

    face::Draw(next_, look_);
    if (dirty || next_ != shown_) {
        shown_ = next_;
        lv_obj_invalidate(face_);
    }
}

// 连着的点合成一块一块地画，省时间
void FaceDisplay::DrawBits(lv_layer_t* layer, const face::Bits& bits) {
    auto on = [&](int x, int y) { return (bits[y * 16 + x / 8] & (0x80 >> (x % 8))) != 0; };
    auto same = [&](int y, int from, int to) {  // 这一行也正好有从 from 到 to 的一段
        if ((from > 0 && on(from - 1, y)) || (to < 128 && on(to, y))) {
            return false;
        }
        for (int x = from; x < to; x++) {
            if (!on(x, y)) {
                return false;
            }
        }
        return true;
    };
    for (int y = 0; y < 64; y++) {
        for (int x = 0; x < 128; x++) {
            if (!on(x, y)) {
                continue;
            }
            int start = x, h = 1;
            while (x < 128 && on(x, y)) {
                x++;
            }
            if (y > 0 && same(y - 1, start, x)) {
                continue;  // 上一行那段已经连它一起画了
            }
            while (y + h < 64 && same(y + h, start, x)) {
                h++;
            }
            Box(layer, start, y, x - start, h, 0, On());
        }
    }
}

void FaceDisplay::DrawCountdown(lv_layer_t* layer) {
    int left = std::max(0, countdown_shown_);
    // 一小时以内显示 分:秒，以上显示 时:分
    int a = left >= 3600 ? left / 3600 : left / 60;
    int b = left >= 3600 ? left / 60 % 60 : left % 60;
    a = std::min(a, 99);
    Digit(layer, 6, 12, a / 10);
    Digit(layer, 33, 12, a % 10);
    Box(layer, 61, 22, 5, 5, 1, On());
    Box(layer, 61, 37, 5, 5, 1, On());
    Digit(layer, 73, 12, b / 10);
    Digit(layer, 100, 12, b % 10);
}

void FaceDisplay::Draw(lv_layer_t* layer) {
    Box(layer, 0, 0, 128, 64, 0, Off());
    if (bitmap_until_us_ != 0) {
        DrawBits(layer, bitmap_);
        return;
    }
    if (countdown_end_us_ != 0 && countdown_shown_ > 0) {
        DrawCountdown(layer);
        return;
    }
    DrawBits(layer, shown_);
}
