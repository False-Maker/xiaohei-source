#ifndef XIAOHEI_FACE_ART_H_
#define XIAOHEI_FACE_ART_H_

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>

// 小黑的脸怎么画，全在这一个文件里：128x64 单色，不依赖屏幕库，电脑上直接就能编出来看（firmware/preview/run.sh）。
namespace face {

enum class Mood {
    kNeutral, kHappy, kLaughing, kSad, kCrying, kAngry, kSurprised, kLoving,
    kEmbarrassed, kThinking, kWinking, kCool, kSleepy, kConfused,
};

struct Look {
    Mood mood = Mood::kNeutral;
    bool listening = false;  // 正听人说话
    float lid = 1;           // 眼睛睁开几成
    float talk = 0;          // 嘴张开几成，跟着喇叭里的声音走
    float gaze_x = 0, gaze_y = 0;
    int ms = 0;              // 走到第几毫秒，会动的零件照着它动
};

// 每行 16 字节，高位在左，1 表示点亮
using Bits = std::array<uint8_t, 128 * 64 / 8>;

class Painter {
public:
    Painter(Bits& bits, const Look& look) : bits_(bits), l_(look), s_(look.ms / 1000.0f) {}

    void Draw() {
        bits_.fill(0);
        switch (l_.mood) {
            case Mood::kNeutral: Neutral(); break;
            case Mood::kHappy: Happy(); break;
            case Mood::kLaughing: Laughing(); break;
            case Mood::kSad: Sad(); break;
            case Mood::kCrying: Crying(); break;
            case Mood::kAngry: Angry(); break;
            case Mood::kSurprised: Surprised(); break;
            case Mood::kLoving: Loving(); break;
            case Mood::kEmbarrassed: Embarrassed(); break;
            case Mood::kThinking: Thinking(); break;
            case Mood::kWinking: Winking(); break;
            case Mood::kCool: Cool(); break;
            case Mood::kSleepy: Sleepy(); break;
            case Mood::kConfused: Confused(); break;
        }
    }

private:
    static constexpr float kLeft = 33.5f, kRight = 94.5f, kEyeY = 26.5f, kMouthY = 46;

    struct Eye {
        float w = 28, h = 34;
        float pupil = 1;               // 瞳孔大小
        float in = 0, out = 0;         // 上眼皮靠鼻子、靠外那头各压下来多少
        float cheek = 0;               // 脸颊把下眼皮顶上来多少
        float look_x = 0, look_y = 0;  // 眼珠偏到哪儿
    };

    // ---- 笔 ----
    template <typename F>
    void Fill(float x0, float y0, float x1, float y1, bool on, F inside) {
        for (int y = std::max(0, (int)std::floor(y0)); y <= std::min(63, (int)std::ceil(y1)); y++) {
            for (int x = std::max(0, (int)std::floor(x0)); x <= std::min(127, (int)std::ceil(x1)); x++) {
                if (inside((float)x, (float)y)) {
                    uint8_t bit = 0x80 >> (x % 8);
                    uint8_t& cell = bits_[y * 16 + x / 8];
                    cell = on ? cell | bit : cell & ~bit;
                }
            }
        }
    }
    void Oval(float cx, float cy, float w, float h, bool on = true) {
        Fill(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, on, [=](float x, float y) {
            float u = (x - cx) / (w / 2), v = (y - cy) / (h / 2);
            return u * u + v * v <= 0.96f;
        });
    }
    void Line(float x1, float y1, float x2, float y2, float width, bool on = true) {
        float r = width / 2, dx = x2 - x1, dy = y2 - y1, d2 = std::max(dx * dx + dy * dy, 0.001f);
        Fill(std::min(x1, x2) - r, std::min(y1, y2) - r, std::max(x1, x2) + r, std::max(y1, y2) + r, on,
             [=](float x, float y) {
                 float k = std::clamp(((x - x1) * dx + (y - y1) * dy) / d2, 0.0f, 1.0f);
                 float a = x - x1 - k * dx, b = y - y1 - k * dy;
                 return a * a + b * b <= r * r;
             });
    }
    // 一条弧：两头在 y，中间比两头低 bend（负的就是往上拱）
    void Arc(float cx, float y, float w, float bend, float width, bool on = true) {
        float px = cx - w / 2, py = y;
        for (int i = 1; i <= 10; i++) {
            float u = i / 5.0f - 1, nx = cx + u * w / 2, ny = y + bend * (1 - u * u);
            Line(px, py, nx, ny, width, on);
            px = nx;
            py = ny;
        }
    }
    void Heart(float cx, float cy, float r, bool on = true) {
        Fill(cx - r * 1.3f, cy - r * 1.3f, cx + r * 1.3f, cy + r * 1.3f, on, [=](float x, float y) {
            float u = (x - cx) / r, v = (cy - y) / r + 0.12f, a = u * u + v * v - 1;
            return a * a * a - u * u * v * v * v <= 0;
        });
    }

    // ---- 零件 ----
    void DrawEye(float cx, const Eye& e, float cy = kEyeY) {
        float side = cx < 64 ? 1 : -1;  // 鼻子在哪边
        float h = e.h * l_.lid;
        if (h < 5) {  // 眨眼那一下，合成一条线
            Line(cx - e.w / 2 + 2, cy + 3, cx + e.w / 2 - 2, cy + 3, 3);
            return;
        }
        auto round = [](float v) { return v * v * (0.45f + 0.55f * v * v); };  // 方中带圆，比 pow 快得多
        auto open = [=, this](float x, float y) {
            float u = (x - cx) / (e.w / 2), v = (y - cy) / (h / 2);
            float in = 0.5f + 0.5f * u * side;  // 1 是靠鼻子那头
            return round(u) + round(v) <= 0.98f &&
                   y >= cy - h / 2 + (e.out + (e.in - e.out) * in) * l_.lid &&
                   y <= cy + h / 2 - e.cheek * l_.lid * (1 - 0.6f * u * u);
        };
        Fill(cx - e.w / 2, cy - h / 2, cx + e.w / 2, cy + h / 2, true, open);
        if (e.pupil <= 0) {
            return;
        }
        float pw = 15 * e.pupil, ph = 19 * e.pupil * l_.lid;
        float room_x = std::max(0.0f, (e.w - pw) / 2 - 1.5f), room_y = std::max(0.0f, (h - ph) / 2 - 1.5f);
        float px = cx + std::clamp(side * 1.5f + e.look_x + l_.gaze_x, -room_x, room_x);
        float py = cy + std::clamp((e.look_y + l_.gaze_y) * l_.lid, -room_y, room_y);
        auto in_pupil = [=](float x, float y) {
            float u = (x - px) / (pw / 2), v = (y - py) / (ph / 2);
            return u * u + v * v <= 0.96f;
        };
        Fill(px - pw / 2, py - ph / 2, px + pw / 2, py + ph / 2, false, in_pupil);
        // 眼里的光点，只画在瞳孔里、眼皮没盖住的地方
        float gx = px - pw * 0.18f, gy = py - ph * 0.2f, gr = std::max(1.6f, 3.0f * e.pupil * l_.lid);
        Fill(gx - gr, gy - gr, gx + gr, gy + gr, true, [=](float x, float y) {
            return (x - gx) * (x - gx) + (y - gy) * (y - gy) < gr * gr * 0.9f && open(x, y);
        });
    }
    void Eyes(const Eye& e) {
        DrawEye(kLeft, e);
        DrawEye(kRight, e);
    }
    // 嘴：不说话是一条弧，说话就张开。bend 正的是笑，负的是撇；open 是不说话时也张着多少
    void Mouth(float w, float bend, float open = 0, float cx = 64, float cy = kMouthY) {
        open += l_.talk * 9;
        if (open < 2) {
            Arc(cx, cy, w, bend, 3);
            return;
        }
        w -= l_.talk * 3;
        float top = std::max(0.0f, bend) * 0.35f + std::min(0.0f, bend), low = std::min(std::max(bend, 0.0f) + open, 61 - cy);
        auto lip = [=](float x, float y, float grow) {
            float u = (x - cx) / (w / 2 + grow);
            if (std::fabs(u) > 1) {
                return false;
            }
            float k = 1 - u * u;
            return y >= cy + top * k - grow && y <= cy + low * std::sqrt(k) + grow;
        };
        Fill(cx - w / 2 - 2, cy + std::min(0.0f, top) - 2, cx + w / 2 + 2, cy + low + 2, true,
             [=](float x, float y) { return lip(x, y, 2); });
        Fill(cx - w / 2, cy + std::min(0.0f, top), cx + w / 2, cy + low, false,
             [=](float x, float y) { return lip(x, y, 0); });
        if (bend > 0 && w > 16 && low - top > 7) {  // 舌头
            float ty = cy + low + 1, tw = w * 0.55f;
            Fill(cx - tw / 2, ty - 5, cx + tw / 2, ty, true, [=](float x, float y) {
                float u = (x - cx) / (tw / 2), v = (y - ty) / 5;
                return u * u + v * v <= 1 && lip(x, y, 0);
            });
        }
    }
    float Wave(float hz, float shift = 0) const { return std::sin((s_ * hz + shift) * 6.2831853f); }
    float Loop(float seconds, float shift = 0) const {  // 0 到 1 一圈一圈地走
        float v = s_ / seconds + shift;
        return v - std::floor(v);
    }

    // ---- 十四种 ----
    void Neutral() {
        if (!l_.listening) {
            Eyes({});
            Mouth(14, 3);
            return;
        }
        Eyes({.w = 30, .h = 36, .pupil = 1.2f});  // 眼睛睁大看着你，两边一圈圈收声音
        Mouth(10, 2, 0, 64, kMouthY + 2);
        int rings = (int)(Loop(1.2f) * 3);
        for (float side : {-1.0f, 1.0f}) {
            for (int i = 0; i < rings; i++) {
                Ripple(64 + side * (60 - i * 6), side, 11 - i * 4);
            }
        }
    }
    void Happy() {
        Eyes({.h = 32, .pupil = 1.1f, .cheek = 8, .look_y = -2});
        Mouth(24, 5, 4);
    }
    void Laughing() {  // > <，笑得一颠一颠
        float y = kEyeY - 1 + Wave(3) * 1.5f;
        for (float side : {-1.0f, 1.0f}) {
            float cx = 64 + side * 31;
            Line(cx + side * 11, y - 10, cx - side * 9, y, 4.5f);
            Line(cx - side * 9, y, cx + side * 11, y + 10, 4.5f);
        }
        Mouth(28, 3, 6 + Wave(3) * 1.5f, 64, kMouthY - 3);
    }
    void Sad() {
        Brow(4, 11);
        Eyes({.h = 30, .pupil = 1.1f, .out = 11, .look_y = 3});
        Mouth(16, -4, 0, 64, kMouthY + 7);
    }
    void Crying() {  // 眼睛闭着，两行泪往下淌
        Brow(5, 12);
        for (float cx : {kLeft, kRight}) {
            Arc(cx, kEyeY - 3, 24, 7, 4);
            for (float side : {-7.0f, 7.0f}) {
                Fill(cx + side - 2, kEyeY + 5, cx + side + 2, 63, true, [&](float x, float y) {
                    return std::fabs(x - cx - side) <= 1.6f && std::fmod(y - s_ * 34 + side + 6400, 13.0f) < 9;
                });
            }
        }
        Mouth(20, -5 + Wave(4), 2, 64, kMouthY + 5);
    }
    void Angry() {
        float shake = Wave(7) * 0.8f;
        for (float side : {-1.0f, 1.0f}) {
            Line(64 + side * 46 + shake, 6, 64 + side * 16 + shake, 17, 5);
        }
        Eyes({.h = 32, .pupil = 0.8f, .in = 14, .out = 3, .look_x = shake});
        Mouth(22, -5, 0, 64 + shake, kMouthY + 8);
        float x = 117, y = 9, r = 4 + Wave(1.5f);  // 额头上的青筋
        for (float a : {-1.0f, 1.0f}) {
            Line(x + a * 2.2f, y - 2.2f, x + a * 2.2f, y - 2.2f - r, 2);
            Line(x + a * 2.2f, y - 2.2f, x + a * (2.2f + r), y - 2.2f, 2);
            Line(x + a * 2.2f, y + 2.2f, x + a * 2.2f, y + 2.2f + r, 2);
            Line(x + a * 2.2f, y + 2.2f, x + a * (2.2f + r), y + 2.2f, 2);
        }
    }
    void Surprised() {
        for (float cx : {kLeft, kRight}) {
            Arc(cx, 5, 20, -3, 3);
        }
        Eye e = {.w = 32, .h = 38, .pupil = 0.55f};
        DrawEye(kLeft, e, 30);
        DrawEye(kRight, e, 30);
        float h = 11 + l_.talk * 7;
        Oval(64, 51, 12, h + 2);
        Oval(64, 51, 7, h - 3, false);
    }
    void Loving() {  // 心形眼睛扑通扑通，边上飘小心心
        float beat = std::max(0.0f, Wave(1.4f)), r = 13 + beat * 2;
        for (float cx : {kLeft, kRight}) {
            Heart(cx, kEyeY, r);
            Oval(cx - 6, kEyeY - 5, 6, 5, false);
        }
        Mouth(18, 5, 1);
        for (float shift : {0.0f, 0.5f}) {
            float k = Loop(2.2f, shift);
            Heart(shift > 0 ? 119 : 9, 58 - k * 50, 3.6f * std::sin(k * 3.14f));
        }
    }
    void Embarrassed() {  // 眼睛躲着看，脸红，冒一滴汗
        float away = Wave(0.35f) > 0 ? -5 : 5;
        Eyes({.h = 27, .pupil = 0.95f, .out = 5, .look_x = away, .look_y = 3});
        for (float cx : {kLeft - 9, kRight - 1}) {
            for (int i = 0; i < 3; i++) {
                Line(cx + i * 5 + 2, 46, cx + i * 5 - 1, 52, 1.6f);
            }
        }
        Squiggle(18, kMouthY + 4);
        Drop(117, 8 + Loop(1.8f) * 14, 4);
    }
    void Thinking() {  // 眼珠往上瞟，三个点一个一个冒
        Line(kLeft - 10, 6, kLeft + 10, 6, 3);
        Line(kRight - 10, 6, kRight + 10, 1.5f, 3);
        Eyes({.h = 30, .in = 3, .out = 3, .look_x = 5, .look_y = -5});
        Mouth(12, 0, 0, 58, kMouthY + 5);
        int dots = (int)(Loop(1.6f) * 4);
        for (int i = 0; i < dots; i++) {
            Oval(98 + i * 9, 55, 5, 5);
        }
    }
    void Winking() {  // 挤一只眼，吐舌头
        DrawEye(kLeft, {.pupil = 1.1f});
        Arc(kRight, kEyeY + 4, 24, -9, 4.5f);
        Mouth(24, 6);
        if (l_.talk < 0.2f) {
            Oval(69, kMouthY + 8.5f, 9, 11);
            Line(69, kMouthY + 6, 69, kMouthY + 10, 1.2f, false);
        }
    }
    void Cool() {  // 墨镜，镜片上一道反光扫过去，歪嘴笑
        float shine = Loop(2.6f) * 90 - 25;
        Line(6, 14, 122, 14, 4);
        for (float cx : {kLeft, kRight}) {
            Fill(cx - 22, 13, cx + 22, 40, true, [=](float x, float y) {
                float u = std::fabs(x - cx), v = y - 13, r = 22 - v * v * 0.013f;
                if (v < 0 || u > r || v > 26 - std::max(0.0f, u - 13) * 1.1f) {
                    return false;
                }
                float k = (x - cx + 22) + v * 0.7f - shine;
                return !(k > 0 && k < 6) && !(k > 9 && k < 11);
            });
        }
        float bend = 4;
        if (l_.talk < 0.2f) {
            Arc(66, kMouthY + 6, 24, bend, 3);
            Line(77, kMouthY + 6, 82, kMouthY + 1, 3);
        } else {
            Mouth(22, bend, 0, 68, kMouthY + 2);
        }
    }
    void Sleepy() {  // 眼皮往下掉，飘 Z
        float droop = 14 + 5 * Wave(0.25f);
        Eyes({.h = 30, .in = droop, .out = droop + 2, .look_y = 5});
        for (float cx : {kLeft, kRight}) {
            Line(cx - 14, kEyeY - 15 + droop, cx + 14, kEyeY - 15 + droop, 3);
        }
        float h = 6 + l_.talk * 8;
        Oval(64, kMouthY + 6, 12 + l_.talk * 3, h + 3);
        Oval(64, kMouthY + 6, 7 + l_.talk * 3, h - 2, false);
        for (float shift : {0.0f, 0.5f}) {
            float k = Loop(3.2f, shift), r = 1.8f + k * 2.6f, x = 115 + k * 7, y = 52 - k * 44;
            Line(x - r, y - r, x + r, y - r, 1.8f);
            Line(x + r, y - r, x - r, y + r, 1.8f);
            Line(x - r, y + r, x + r, y + r, 1.8f);
        }
    }
    void Confused() {  // 一只眼大一只眼小，头顶问号
        Line(kLeft - 11, 5, kLeft + 10, 2, 3);
        Line(kRight - 11, 12, kRight + 11, 13, 3);
        DrawEye(kLeft, {.w = 30, .h = 36, .pupil = 0.8f}, kEyeY + 1);
        DrawEye(kRight, {.w = 26, .h = 22, .pupil = 0.8f, .in = 2, .out = 2}, kEyeY + 2);
        Squiggle(18, kMouthY + 6);
        float x = 118, y = 9 + Wave(0.8f) * 2;
        Arc(x, y - 1, 9, -6, 2.6f);
        Line(x + 4.5f, y - 1, x, y + 5, 2.6f);
        Line(x, y + 5, x, y + 7, 2.6f);
        Oval(x, y + 12, 3.6f, 3.6f);
    }

    void Brow(float in, float out) {  // 眉毛，靠鼻子那头和靠外那头各在多高
        Line(kLeft - 12, out, kLeft + 10, in, 3);
        Line(kRight + 12, out, kRight - 10, in, 3);
    }
    void Squiggle(float w, float y) {  // 抿成波浪的嘴，说话时换成张开的
        if (l_.talk > 0.15f) {
            Mouth(w - 2, 0, 0, 64, y - 3);
            return;
        }
        for (int i = 0; i < 3; i++) {
            Arc(64 + (i - 1) * w / 3, y, w / 3, i % 2 ? 4 : -4, 2.8f);
        }
    }
    void Ripple(float x, float side, float r) {  // 竖着的一小段弧，朝外鼓
        for (int i = 0; i < 6; i++) {
            float a = i / 3.0f - 1, b = (i + 1) / 3.0f - 1;
            Line(x - side * a * a * 3, kEyeY + a * r, x - side * b * b * 3, kEyeY + b * r, 2.2f);
        }
    }
    void Drop(float cx, float cy, float r) {
        Oval(cx, cy, r * 2, r * 2);
        Fill(cx - r, cy - r * 2.2f, cx + r, cy, true, [=](float x, float y) {
            return std::fabs(x - cx) <= (y - cy + r * 2.2f) * 0.42f;
        });
    }

    Bits& bits_;
    const Look& l_;
    float s_;
};

inline void Draw(Bits& bits, const Look& look) { Painter(bits, look).Draw(); }

}  // namespace face

#endif  // XIAOHEI_FACE_ART_H_
