#ifndef XIAOHEI_STATUS_LIGHT_H_
#define XIAOHEI_STATUS_LIGHT_H_

#include <driver/gpio.h>
#include <esp_timer.h>
#include <led_strip.h>

#include <mutex>

#include "led/led.h"

// 板子上那颗彩灯，平时不亮，亮什么颜色由电脑说了算。电脑隔几秒说一次，没消息了就自己灭。
class StatusLight : public Led {
public:
    explicit StatusLight(gpio_num_t gpio) {
        led_strip_config_t strip = {};
        strip.strip_gpio_num = gpio;
        strip.max_leds = 1;
        strip.color_component_format = LED_STRIP_COLOR_COMPONENT_FMT_GRB;
        strip.led_model = LED_MODEL_WS2812;
        led_strip_rmt_config_t rmt = {};
        rmt.resolution_hz = 10 * 1000 * 1000;
        if (led_strip_new_rmt_device(&strip, &rmt, &strip_) != ESP_OK) {
            strip_ = nullptr;
            return;
        }
        led_strip_clear(strip_);
        esp_timer_create_args_t args = {};
        args.callback = [](void* self) { static_cast<StatusLight*>(self)->Set(0, 0); };
        args.arg = this;
        args.name = "status_light";
        esp_timer_create(&args, &off_);
    }

    // rgb 例如 0x200000，seconds 秒后自己灭
    void Set(int rgb, int seconds) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (strip_ == nullptr || off_ == nullptr) {
            return;
        }
        esp_timer_stop(off_);
        if (rgb != shown_) {
            shown_ = rgb;
            led_strip_set_pixel(strip_, 0, rgb >> 16 & 255, rgb >> 8 & 255, rgb & 255);
            led_strip_refresh(strip_);
        }
        if (rgb != 0) {
            esp_timer_start_once(off_, seconds * 1000000LL);
        }
    }

    void OnStateChanged() override {}

private:
    std::mutex mutex_;
    led_strip_handle_t strip_ = nullptr;
    esp_timer_handle_t off_ = nullptr;
    int shown_ = 0;
};

#endif  // XIAOHEI_STATUS_LIGHT_H_
