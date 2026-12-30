#pragma once

#include <atomic>
#include <cstdint>
#include <mutex>
#include <string>
#include <vector>

// 新耳朵：自己练的小模型，只听“小黑”两个字，替换通用的命令词识别。
// 模型在 ear_model.h 里，由 wake/进固件.py 生成；训练和考试都在 wake/。
// 声音每 10 毫秒算一行特征，攒 3 行跑一次模型，连着 5 次（0.15 秒）的平均分过线就算听见。
extern std::atomic<int> xiaohei_ear;       // 1 = 用它，0 = 用原来的命令词识别
extern std::atomic<int> xiaohei_ear_bar;   // 几成把握算听见，1-99
extern std::atomic<int> xiaohei_ear_twice; // 过了线先自己再听一遍，还有几成才应，0 = 不再听
extern std::atomic<int> xiaohei_ear_keep;  // 1 = 把喊的那两秒存下来，以后拿来接着练

// 存下来的一小段。kind：hit 听见了的，near 有点像但没应的（分数过了线的是再听一遍挡下来的），missed 没应、几秒后又喊了一声的前一声
struct EarClip {
    const char* kind = nullptr;
    int score = 0;
    std::string pcm;  // 16000Hz、16 位
};

class Ear {
public:
    static Ear& Get();

    // 第一次用时把模型备好。备不好返回 false，之后也不再试
    bool Ready();

    // 听见了返回几成把握，没听见返回 0。keep：这会儿的声音能不能存；twice：过了线要不要再听一遍
    int Feed(const int16_t* pcm, size_t samples, bool keep, bool twice = true);

    // 停过再听时调用：忘掉停之前的声音，不然会把上一声“小黑”再认一遍
    void Forget() { forget_ = true; }

    // 取走一段存下来的，没有就是空
    EarClip TakeClip();

    int CostUs() const { return cost_us_; }    // 跑一次要多少微秒，30 毫秒跑一次
    int ArenaUsed() const { return arena_used_; }
    int Blocked() const { return blocked_; }    // 开机以来再听一遍挡下几声
    int TakeTop() { return top_.exchange(0); }  // 上次问过以后，最像的时候有几成

private:
    int Tick(bool keep, bool twice);
    int Again();
    void Keep(const char* kind, int score, int64_t end_tick);
    void KeepMissed();

    std::atomic<bool> forget_{true};
    std::atomic<int> cost_us_{0}, arena_used_{0}, top_{0}, blocked_{0};
    int state_ = 0;  // 0 还没备，1 好了，-1 没备成

    int8_t rows_[3 * 40] = {};
    int row_ = 0;
    uint8_t probs_[5] = {};
    int64_t tick_ = 0;       // 跑过多少次
    int64_t fresh_ = 0;      // 这一轮从第几次开始听的
    int64_t fresh_at_ = 0;   // 同上，是第几个采样
    int64_t hit_ = -1000;    // 上次听见是第几次
    int64_t kept_ = -100000;  // 上次存“有点像”是第几次
    int64_t warm_ = -1000;   // 最近一次“有点像”是第几次
    int warm_top_ = 0;       // 这一回最像的时候有几成

    // 最近 8 秒的声音，和每 30 毫秒多响、几成像
    int16_t* sound_ = nullptr;
    int64_t written_ = 0;
    std::vector<uint16_t> loud_;
    std::vector<uint8_t> like_;
    double energy_ = 0;
    int energy_n_ = 0;

    std::mutex clips_mutex_;
    std::vector<EarClip> clips_;
};
