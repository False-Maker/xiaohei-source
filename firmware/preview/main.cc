#include <cstdio>
#include <fstream>
#include <string>
#include <vector>
#include "application.h"
#include "face_display.h"
int64_t fake_now = 10000000;
static uint16_t screen[128 * 64], buf[128 * 64];
static void flush(lv_display_t* d, const lv_area_t* a, uint8_t* px) {
    auto* p = reinterpret_cast<uint16_t*>(px);
    for (int y = a->y1; y <= a->y2; y++) for (int x = a->x1; x <= a->x2; x++) screen[y * 128 + x] = *p++;
    lv_display_flush_ready(d);
}
int main(int argc, char** argv) {
    lv_init();
    auto* d = lv_display_create(128, 64); lv_display_set_flush_cb(d, flush); lv_display_set_buffers(d, buf, nullptr, sizeof(buf), LV_DISPLAY_RENDER_MODE_PARTIAL);
    FaceDisplay face; face.SetupUI();
    auto step = [&](int ms) { for (int i = 0; i < ms; i += 20) { fake_now += 20000; lv_tick_inc(20); lv_timer_handler(); } };
    auto shot = [&](const std::string& name) {
        lv_obj_invalidate(lv_screen_active()); lv_refr_now(nullptr);
        std::ofstream f("/out/" + name + ".pgm", std::ios::binary); f << "P5 128 64 255\n";
        for (auto c : screen) f.put((c & 0x1F) > 15 ? 0 : 255);  // 和固件一样：不够白就算点亮
    };
    auto& app = Application::GetInstance();
    step(600);
    int n = 0; char id[8];
    for (const char* m : {"neutral","happy","laughing","sad","crying","angry","surprised","loving","embarrassed","thinking","winking","cool","sleepy","confused"}) {
        face.SetEmotion(m); step(280); snprintf(id, sizeof id, "%02d_", n++); shot(std::string(id) + m);
        }
    // 说话：嘴跟着声音张合，停了就合上
    // 各状态自己换脸
    bool ok = true;
    auto dots = [&]() { lv_obj_invalidate(lv_screen_active()); lv_refr_now(nullptr); uint32_t h = 0; for (auto c : screen) h = h * 31 + ((c & 0x1F) <= 15); return h; };
    auto expect = [&](const char* what, bool good) { printf("%s %s\n", good ? "对" : "错", what); ok = ok && good; };
    auto is = [&](face::Mood m) { return face.Showing() == m; };
    static bool lost; face.lost = [] { return lost; };
    app.state = kDeviceStateIdle; face.SetEmotion("neutral"); step(300); shot("14_idle"); lost = true; step(300); expect("断线：难过", is(face::Mood::kSad)); lost = false; step(300); expect("连回来：平静", is(face::Mood::kNeutral));
    app.state = kDeviceStateListening; step(900); shot("15_listening"); expect("听：平静的底子", is(face::Mood::kNeutral));
    app.state = kDeviceStateSpeaking; step(300); expect("听完还没开口：思考", is(face::Mood::kThinking)); step(6000); expect("想多久都是思考", is(face::Mood::kThinking));
    face.SetEmotion("winking"); step(300); expect("大脑挑了脸：马上换", is(face::Mood::kWinking)); step(4000); expect("没出声也留着（没接话的疑惑脸靠它）", is(face::Mood::kWinking));
    for (int i = 0; i < 20; i++) { face.voice = 2000; step(60); } expect("说着话：还是它挑的脸", is(face::Mood::kWinking));
    step(1500); expect("句子之间停一下：不变", is(face::Mood::kWinking)); step(1500); expect("停久了，在查东西：思考", is(face::Mood::kThinking));
    face.voice = 2000; step(240); expect("接着说：换回来", is(face::Mood::kWinking));
    app.state = kDeviceStateListening; face.SetEmotion("neutral"); step(300); app.state = kDeviceStateSpeaking; face.voice = 2000; step(300); expect("没挑脸就开口：平静", is(face::Mood::kNeutral));
    face.SetEmotion("happy"); app.state = kDeviceStateSpeaking; step(420); shot("20_talk_quiet");
    face.voice = 1200; step(60); shot("21_talk_soft"); face.voice = 4000; step(60); shot("22_talk_loud"); step(600); shot("23_talk_stop");
    face.StartCountdown(754); step(1100); shot("24_countdown"); face.StartCountdown(0); step(100);
    // 图：聊着时特意写的一直留着；待机时来的，一开始听就让开；跟提醒一起到的留着
    std::ifstream b("/in/bitmap.txt"); std::string s; b >> s;
    ok = face.ShowBitmap(s, 5) && ok; step(100); shot("25_bitmap"); auto text = dots();
    app.state = kDeviceStateListening; step(1000); expect("聊着时写的字还在", dots() == text);
    step(4500); expect("到时间换回脸", dots() != text);
    app.state = kDeviceStateIdle; step(100); face.ShowBitmap(s, 15); step(9000); expect("待机的图一直盖着脸", dots() == text);
    face.ShowBitmap(s, 15); step(9000); expect("续上了不闪脸", dots() == text);
    app.state = kDeviceStateConnecting; step(100); expect("一喊就露脸", dots() != text);
    app.state = kDeviceStateIdle; step(100); face.ShowBitmap(s, 15); step(60); app.state = kDeviceStateNotifying; step(3000); expect("跟提醒一起到的图留着", dots() == text);
    app.state = kDeviceStateIdle; step(100); face.ShowBitmap(s, 6); step(2000); app.state = kDeviceStateNotifying; step(100); expect("念提醒时时钟让开", dots() != text);
    app.state = kDeviceStateSpeaking; face.SetEmotion("cool"); step(300); shot("26_after");
    return ok ? 0 : 1;
}
