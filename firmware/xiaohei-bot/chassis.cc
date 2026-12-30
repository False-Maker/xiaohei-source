#include "chassis.h"

#include <driver/gpio.h>
#include <driver/ledc.h>
#include <esp_log.h>
#include <freertos/task.h>

#include <algorithm>
#include <iterator>
#include <vector>

#include "config.h"
#include "settings.h"

#define TAG "Chassis"

namespace {
constexpr int kDutyMax = 1023;
// 电机和主控共用供电，满速启停会把电压拉低，所以限速，而且慢慢加上去
constexpr int kPowerDefault = 68;  // 百分之几
constexpr int kHzDefault = 20000;
constexpr int kRampSteps = 5;
constexpr int kRampStepMs = 12;
constexpr uint16_t kMaxStepMs = 2000;
constexpr ledc_timer_t kTimer = LEDC_TIMER_3;
constexpr ledc_channel_t kChannels[4] = {LEDC_CHANNEL_4, LEDC_CHANNEL_5, LEDC_CHANNEL_6,
                                         LEDC_CHANNEL_7};
constexpr gpio_num_t kPins[4] = {MOTOR_LEFT_A_PIN, MOTOR_LEFT_B_PIN, MOTOR_RIGHT_A_PIN,
                                 MOTOR_RIGHT_B_PIN};

void SetDuty(int index, int duty) {
    ledc_set_duty(LEDC_LOW_SPEED_MODE, kChannels[index], std::clamp(duty, 0, kDutyMax));
    ledc_update_duty(LEDC_LOW_SPEED_MODE, kChannels[index]);
}
}  // namespace

Chassis::Chassis() {
    ledc_timer_config_t timer = {};
    timer.speed_mode = LEDC_LOW_SPEED_MODE;
    timer.duty_resolution = LEDC_TIMER_10_BIT;
    timer.timer_num = kTimer;
    timer.freq_hz = 20000;
    timer.clk_cfg = LEDC_AUTO_CLK;
    ESP_ERROR_CHECK(ledc_timer_config(&timer));
    for (size_t i = 0; i < std::size(kPins); i++) {
        ledc_channel_config_t channel = {};
        channel.gpio_num = kPins[i];
        channel.speed_mode = LEDC_LOW_SPEED_MODE;
        channel.channel = kChannels[i];
        channel.timer_sel = kTimer;
        channel.duty = 0;
        ESP_ERROR_CHECK(ledc_channel_config(&channel));
    }

    for (gpio_num_t pin : kPins) {
        gpio_input_enable(pin);  // 边输出边读回来，自查引脚有没有真的出电
    }

    Settings settings("chassis", false);
    SetPower(settings.GetInt("power", kPowerDefault), settings.GetInt("hz", kHzDefault), false);
    swap_ = settings.GetInt("swap", 0) != 0;
    invert_left_ = settings.GetInt("inv_left", 0) != 0;
    invert_right_ = settings.GetInt("inv_right", 0) != 0;

    queue_ = xQueueCreate(64, sizeof(Step));
    xTaskCreate([](void* self) { static_cast<Chassis*>(self)->Run(); }, "chassis", 3072, this, 3,
                nullptr);
}

void Chassis::Drive(int left, int right) {
    if (swap_) {
        std::swap(left, right);
    }
    if (invert_left_) {
        left = -left;
    }
    if (invert_right_) {
        right = -right;
    }
    SetDuty(0, left > 0 ? left : 0);
    SetDuty(1, left < 0 ? -left : 0);
    SetDuty(2, right > 0 ? right : 0);
    SetDuty(3, right < 0 ? -right : 0);
}

void Chassis::Run() {
    Step step;
    while (true) {
        if (xQueueReceive(queue_, &step, portMAX_DELAY) != pdTRUE) {
            continue;
        }
        for (int i = 1; i <= kRampSteps; i++) {
            int duty = duty_ * i / kRampSteps;
            Drive(step.left * duty, step.right * duty);
            vTaskDelay(pdMS_TO_TICKS(kRampStepMs));
        }
        int high[4] = {};
        constexpr int kSamples = 1000;
        for (int n = 0; n < kSamples; n++) {
            for (int i = 0; i < 4; i++) {
                high[i] += gpio_get_level(kPins[i]);
            }
        }
        for (int i = 0; i < 4; i++) {
            pins_[i] = high[i] * 100 / kSamples;
        }
        vTaskDelay(pdMS_TO_TICKS(std::min(step.ms, kMaxStepMs)));
        Drive(0, 0);
        vTaskDelay(pdMS_TO_TICKS(60));
    }
}

bool Chassis::Move(const std::string& action) {
    std::vector<Step> steps;
    if (action == "forward") {
        steps = {{1, 1, 250}};
    } else if (action == "back") {
        steps = {{-1, -1, 250}};
    } else if (action == "left") {
        steps = {{-1, 1, 180}};
    } else if (action == "right") {
        steps = {{1, -1, 180}};
    } else if (action == "wiggle") {
        steps = {{-1, 1, 100}, {1, -1, 200}, {-1, 1, 200}, {1, -1, 100}};
    } else if (action == "spin") {
        steps = {{1, -1, 400}, {1, -1, 400}, {1, -1, 400}};
    } else if (action == "shake") {
        steps = {{-1, 1, 50}, {1, -1, 50}, {-1, 1, 50}, {1, -1, 50}, {-1, 1, 50}, {1, -1, 50}};
    } else {
        ESP_LOGW(TAG, "Unknown action: %s", action.c_str());
        return false;
    }
    for (const auto& step : steps) {
        if (xQueueSend(queue_, &step, 0) != pdTRUE) {
            ESP_LOGW(TAG, "Too many moves queued");
            return false;
        }
    }
    return true;
}

void Chassis::SetPower(int percent, int hz, bool save) {
    percent = std::clamp(percent, 10, 100);
    hz = std::clamp(hz, 200, 20000);
    duty_ = kDutyMax * percent / 100;
    ledc_set_freq(LEDC_LOW_SPEED_MODE, kTimer, hz);
    if (save) {
        Settings settings("chassis", true);
        settings.SetInt("power", percent);
        settings.SetInt("hz", hz);
    }
    ESP_LOGI(TAG, "Power %d%%, %d Hz", percent, hz);
}

bool Chassis::Test(int left, int right, int ms) {
    Step step = {};
    step.left = std::clamp(left, -1, 1);
    step.right = std::clamp(right, -1, 1);
    step.ms = std::clamp<int>(ms, 50, kMaxStepMs);
    return xQueueSend(queue_, &step, 0) == pdTRUE;
}

std::string Chassis::PinReport() const {
    std::string out;
    for (int i = 0; i < 4; i++) {
        out += (i ? "-" : "") + std::to_string(pins_[i].load());
    }
    return out;
}

void Chassis::Stop() { xQueueReset(queue_); }

void Chassis::Calibrate(bool swap_wheels, bool invert_left, bool invert_right) {
    Settings settings("chassis", true);
    settings.SetInt("swap", swap_wheels);
    settings.SetInt("inv_left", invert_left);
    settings.SetInt("inv_right", invert_right);
    swap_ = swap_wheels;
    invert_left_ = invert_left;
    invert_right_ = invert_right;
}
