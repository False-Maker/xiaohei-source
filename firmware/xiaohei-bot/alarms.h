#ifndef XIAOHEI_ALARMS_H_
#define XIAOHEI_ALARMS_H_

#include <atomic>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>

// 存在机器人自己身上的闹钟和提醒。平时由电脑念；到点了电脑不在，就自己念。
// 电脑把接下来几天要响的打成一包发来（格式见 brain.py 的 alarm_pack），原样存进闪存，断电也在。
class Alarms {
public:
    using ShowHandler = std::function<void(const std::string& image, int seconds)>;

    // away：电脑现在是不是联系不上
    void Start(ShowHandler show, std::function<bool()> away);

    bool Store(const std::string& pack);

    // 有正在响的就停掉，返回刚才有没有在响
    bool Stop();

    bool Ringing() const { return ringing_; }

    std::string Id();    // 现在存的是哪一包，空的是 "0"
    std::string Rang();  // 自己念过、电脑还不知道的，逗号隔开
    void ForgetRang(const std::string& told);

    // 刚联系上电脑：在这之前到点的，电脑已经念了
    void Contacted();

private:
    std::mutex mutex_;
    std::string pack_;
    std::string rang_;
    uint32_t done_until_ = 0;  // 这个时间以前到点的都处理过了
    std::atomic<bool> ringing_{false};
    std::atomic<bool> playing_{false};
    ShowHandler show_;
    std::function<bool()> away_;

    void Load();
    void Run();
    void Tick();
    void Ring(const std::string& image, const std::string& sound, int times);
};

#endif  // XIAOHEI_ALARMS_H_
