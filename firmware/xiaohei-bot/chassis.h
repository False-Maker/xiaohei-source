#ifndef XIAOHEI_CHASSIS_H_
#define XIAOHEI_CHASSIS_H_

#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>

#include <atomic>
#include <string>

// 两个轮子。所有动作都是固定的一小步，做完自动停，不提供“一直走”。
class Chassis {
public:
    Chassis();
    // forward / back / left / right / wiggle / spin / shake。不认识的动作返回 false。
    bool Move(const std::string& action);
    // 丢掉没做完的动作，马上停
    void Stop();
    // 装好后发现方向反了，用这个改，存在机器人里，不用重刷
    void Calibrate(bool swap_wheels, bool invert_left, bool invert_right);
    // 力气 10-100（百分之几）和 PWM 频率；save 为假时重启就恢复，试大劲时用
    void SetPower(int percent, int hz, bool save);
    // 单独转某个轮子：1 往前，-1 往后，0 不动；最长 2 秒
    bool Test(int left, int right, int ms);
    // 最近一次转动时，IN1..IN4 四根引脚各有百分之几的时间是高电平，"-" 隔开
    std::string PinReport() const;

private:
    std::atomic<int> duty_{700};
    std::atomic<int> pins_[4] = {};
    struct Step {
        int8_t left;   // -1 后退，0 停，1 前进
        int8_t right;
        uint16_t ms;
    };

    QueueHandle_t queue_ = nullptr;
    volatile bool swap_ = false;
    volatile bool invert_left_ = false;
    volatile bool invert_right_ = false;

    void Drive(int left, int right);
    void Run();
};

#endif  // XIAOHEI_CHASSIS_H_
