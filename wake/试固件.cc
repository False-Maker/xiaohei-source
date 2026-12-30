// 在 Mac 上跑固件里那份 ear.cc。用法见 试固件.sh：试固件 [门槛] [再听还要几成] 段.pcm…（16000Hz、16 位、单声道）
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#define private public   // 要直接看“再听一遍”给了几成
#include "ear.h"
extern "C" int64_t esp_timer_get_time() { return 0; }
int main(int argc, char** argv) {
    xiaohei_ear_bar = atoi(argv[1]);
    xiaohei_ear_twice = atoi(argv[2]);
    if (!Ear::Get().Ready()) { return 1; }
    for (int a = 3; a < argc; a++) {
        std::ifstream f(argv[a], std::ios::binary);
        std::string s((std::istreambuf_iterator<char>(f)), {});
        auto* x = reinterpret_cast<const int16_t*>(s.data());
        size_t n = s.size() / 2;
        Ear::Get().Forget();
        printf("%s\n听见", argv[a]);
        for (size_t i = 0; i < n; i += 512) {  // 真机上一次喂 512 个
            if (int p = Ear::Get().Feed(x + i, std::min<size_t>(512, n - i), true)) { printf(" %.2f=%d", i / 16000.0, p); }
        }
        printf("\n最像");
        Ear::Get().TakeTop();
        Ear::Get().Forget();
        for (size_t i = 0; i < n; i += 4800) {
            Ear::Get().Feed(x + i, std::min<size_t>(4800, n - i), false);
            printf(" %d", Ear::Get().TakeTop());
        }
        printf("\n整段再听 %d\n存了", Ear::Get().Again());
        for (EarClip c; (c = Ear::Get().TakeClip()).kind;) { printf(" %s-%d-%.2f秒", c.kind, c.score, c.pcm.size() / 32000.0); }
        printf("\n");
    }
    printf("挡下 %d 声\n", Ear::Get().Blocked());
}
