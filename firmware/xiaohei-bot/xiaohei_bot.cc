#include <driver/i2c_master.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lcd_panel_vendor.h>
#include <esp_heap_caps.h>
#include <esp_log.h>
#include <esp_system.h>
#include <esp_timer.h>
#include <sys/time.h>

#include <algorithm>
#include <atomic>
#include <ctime>

#include "alarms.h"
#include "application.h"
#include "assets/lang_config.h"
#include "brain_link.h"
#include "button.h"
#include "chassis.h"
#include "config.h"
#include "ear.h"
#include "face_display.h"
#include "mcp_server.h"
#include "metered_codec.h"
#include "settings.h"
#include "status_light.h"
#include "wifi_board.h"
#include "wifi_manager.h"

#define TAG "XiaoheiBot"

extern std::atomic<int> xiaohei_wake_bench;  // 在 custom_wake_word.cc 里
extern std::atomic<int> xiaohei_wake_last, xiaohei_wake_short;
extern int XiaoheiWakeRebuild();              // 同上，返回用了几毫秒，-1 是没建成

namespace {
// 听名字的模型开久了会变迟钝，隔一阵趁安静重建一次。0 = 不自动
constexpr int kWakeRefreshMinutes = 10;
constexpr int kQuietLevel = 900;  // 平均音量比这小，算没人在说话
constexpr size_t kLowMemory = 1024 * 1024;  // 重建一次会漏掉两三 KB，攒到剩这么点就重启，免得半路死机
constexpr int kDoubleTap = 1, kStopTap = 2;  // 报给电脑的按键
std::atomic<int> wake_refresh_minutes{kWakeRefreshMinutes};
std::atomic<int64_t> wake_built_us{0};
std::atomic<int> wake_build_ms{0};
Alarms alarms;
std::atomic<bool> pretend_talking{false};  // 测试用，当它正在说话
std::atomic<const char*> last_prompt{"none"};  // 最近一次自己放的提示音，查问题用

int SecondsSince(int64_t us) { return static_cast<int>((esp_timer_get_time() - us) / 1000000); }

// 开没开、几成把握算听见、喊声存不存、上次报完以后最像的有几成、跑一次多少微秒、开机以来再听一遍挡下几声
std::string EarReport() {
    char text[64];
    snprintf(text, sizeof(text), "&ear=%d-%d-%d-%d-%d-%d", xiaohei_ear.load(), xiaohei_ear_bar.load(), xiaohei_ear_keep.load(),
             Ear::Get().TakeTop(), Ear::Get().CostUs(), Ear::Get().Blocked());
    return text;
}

// 要在主任务里、空闲时做。afe 是前面那段声音处理，关一下再开就会清掉旧数据
void RefreshWake(bool model, bool afe) {
    auto& app = Application::GetInstance();
    if (app.GetDeviceState() != kDeviceStateIdle) {
        return;
    }
    auto& audio = app.GetAudioService();
    if (afe) {
        audio.EnableWakeWordDetection(false);
    }
    if (model && xiaohei_ear == 1) {  // 新耳朵不会越听越迟钝，用不着重建
        wake_built_us = esp_timer_get_time();
    } else if (model) {
        int ms = heap_caps_get_free_size(MALLOC_CAP_SPIRAM) < kLowMemory ? -1 : XiaoheiWakeRebuild();
        if (ms < 0) {
            ESP_LOGE(TAG, "Wake model rebuild failed or memory is low, reboot");
            app.Reboot();
            return;
        }
        wake_build_ms = ms;
        wake_built_us = esp_timer_get_time();
    }
    if (afe) {
        audio.EnableWakeWordDetection(true);
    }
}
}  // namespace

// custom_wake_word.cc 会调用：喇叭里是不是正放着它自己的话
bool XiaoheiTalking() {
    return Application::GetInstance().GetDeviceState() == kDeviceStateSpeaking || alarms.Ringing() ||
           (pretend_talking && xiaohei_wake_bench >= 0);
}

// application.cc 会调用：连不上电脑时放哪句
std::string_view XiaoheiErrorSound() {
    bool wifi = WifiManager::GetInstance().IsConnected();
    bool cloud = BrainLink::OnCloud();
    last_prompt = !wifi ? "nowifi" : cloud ? "nocloud" : "nomac";
    BrainLink::Hurry();
    return Lang::Sounds::OGG_EXCLAMATION;
}

// application.cc 会调用：听见名字了，马上响一声
std::string_view XiaoheiWakeSound() {
    last_prompt = "wake";
    alarms.Stop();  // 自己在响闹钟时叫它，就是听见了
    return Lang::Sounds::OGG_POPUP;
}

// wifi_board.cc 会调用：自己重启来重连的，就不用再念“进入配网模式”
std::string_view XiaoheiConfigSound() {
    bool quiet = BrainLink::Retrying();
    last_prompt = quiet ? "config-quiet" : "config";
    return quiet ? std::string_view() : Lang::Sounds::OGG_WIFICONFIG;
}

class XiaoheiBot : public WifiBoard {
private:
    i2c_master_bus_handle_t i2c_bus_ = nullptr;
    esp_lcd_panel_io_handle_t panel_io_ = nullptr;
    esp_lcd_panel_handle_t panel_ = nullptr;
    FaceDisplay* face_ = nullptr;  // 屏幕没接好时为空，其他功能照常
    Display* display_ = nullptr;
    Button boot_button_;
    Chassis chassis_;
    BrainLink brain_;
    std::atomic<int> taps_{0};            // 还没告诉电脑的按键
    int taps_sent_ = 0;                   // 这两个是正在告诉的，只在 brain_link 任务里用
    std::string rang_sent_;
    std::atomic<int64_t> alarm_until_{0};  // 电脑那边的闹钟响到什么时候，这之前按一下就关

    void InitializeDisplay() {
        i2c_master_bus_config_t bus_config = {};
        bus_config.i2c_port = I2C_NUM_0;
        bus_config.sda_io_num = DISPLAY_SDA_PIN;
        bus_config.scl_io_num = DISPLAY_SCL_PIN;
        bus_config.clk_source = I2C_CLK_SRC_DEFAULT;
        bus_config.glitch_ignore_cnt = 7;
        bus_config.flags.enable_internal_pullup = 1;
        ESP_ERROR_CHECK(i2c_new_master_bus(&bus_config, &i2c_bus_));

        // 主控板单独插电脑调试时没有屏幕，这时不能死机
        if (i2c_master_probe(i2c_bus_, 0x3C, 100) != ESP_OK) {
            ESP_LOGE(TAG, "No OLED found, check the screen wires");
            display_ = new NoDisplay();
            return;
        }

        esp_lcd_panel_io_i2c_config_t io_config = {};
        io_config.dev_addr = 0x3C;
        io_config.scl_speed_hz = 400 * 1000;
        io_config.control_phase_bytes = 1;
        io_config.dc_bit_offset = 6;
        io_config.lcd_cmd_bits = 8;
        io_config.lcd_param_bits = 8;
        ESP_ERROR_CHECK(esp_lcd_new_panel_io_i2c(i2c_bus_, &io_config, &panel_io_));

        esp_lcd_panel_ssd1306_config_t ssd1306_config = {.height = DISPLAY_HEIGHT};
        esp_lcd_panel_dev_config_t panel_config = {};
        panel_config.reset_gpio_num = GPIO_NUM_NC;
        panel_config.bits_per_pixel = 1;
        panel_config.vendor_config = &ssd1306_config;
        ESP_ERROR_CHECK(esp_lcd_new_panel_ssd1306(panel_io_, &panel_config, &panel_));
        ESP_ERROR_CHECK(esp_lcd_panel_reset(panel_));
        if (esp_lcd_panel_init(panel_) != ESP_OK) {
            ESP_LOGE(TAG, "Failed to initialize display");
            display_ = new NoDisplay();
            return;
        }
        ESP_ERROR_CHECK(esp_lcd_panel_invert_color(panel_, false));
        ESP_ERROR_CHECK(esp_lcd_panel_disp_on_off(panel_, true));

        Settings settings("xiaohei", false);
        bool upright = settings.GetInt("flip", 0) == 0;
        face_ = new FaceDisplay(panel_io_, panel_, DISPLAY_WIDTH, DISPLAY_HEIGHT, upright, upright);
        face_->lost = &BrainLink::Away;
        display_ = face_;
    }

    void InitializeButtons() {
        // 按键回调跑在 esp_timer 任务里，栈只有 3.5KB，放声音要换到主任务去做
        boot_button_.OnClick([this]() {
            if (Application::GetInstance().GetDeviceState() == kDeviceStateStarting && !alarms.Ringing()) {
                EnterWifiConfigMode();
                return;
            }
            Application::GetInstance().Schedule([this]() { Press(1); });
        });
        boot_button_.OnDoubleClick([this]() { Application::GetInstance().Schedule([this]() { Press(2); }); });
        boot_button_.OnLongPress([this]() { EnterWifiConfigMode(); });
    }

    // 响闹钟时怎么按都是关；平时按一下说话，按两下安静一小时（由电脑来定）
    void Press(int clicks) {
        auto& app = Application::GetInstance();
        auto state = app.GetDeviceState();
        if (StopAlarm()) {
            return;
        }
        if (clicks == 2) {
            if (state == kDeviceStateIdle || state == kDeviceStateNotifying) {
                app.GetAudioService().PlaySound(Lang::Sounds::OGG_POPUP);
            }
            taps_ |= kDoubleTap;
            BrainLink::Kick();
        } else {
            app.ToggleChatState();
        }
    }

    bool StopAlarm() {
        if (alarms.Stop()) {
            return true;
        }
        auto state = Application::GetInstance().GetDeviceState();
        if ((state != kDeviceStateIdle && state != kDeviceStateNotifying) ||
            alarm_until_.exchange(0) < esp_timer_get_time()) {
            return false;
        }
        BrainLink::SkipListen();
        Application::GetInstance().EndNotification();
        taps_ |= kStopTap;
        BrainLink::Kick();
        return true;
    }

    bool ShowBitmap(const std::string& data, int seconds) {
        return face_ != nullptr && face_->ShowBitmap(data, seconds);
    }

    void StartCountdown(int seconds) {
        if (face_ != nullptr) {
            face_->StartCountdown(seconds);
        }
    }

    void FlipScreen() {
        {
            Settings settings("xiaohei", true);
            settings.SetInt("flip", settings.GetInt("flip", 0) == 0);
        }
        Application::GetInstance().Schedule([]() { Application::GetInstance().Reboot(); });
    }

    // 对话进行中，指令从服务器走 MCP 过来
    void InitializeTools() {
        auto& mcp = McpServer::GetInstance();
        mcp.AddTool("self.chassis.move",
                    "Move one small step: forward, back, left, right, wiggle, spin, shake",
                    PropertyList({Property("action", kPropertyTypeString)}),
                    [this](const PropertyList& p) -> ReturnValue {
                        return chassis_.Move(p["action"].value<std::string>());
                    });
        mcp.AddTool("self.chassis.stop", "Stop moving", PropertyList(),
                    [this](const PropertyList&) -> ReturnValue {
                        chassis_.Stop();
                        return true;
                    });
        mcp.AddTool("self.screen.show_bitmap", "Show a 128x64 1-bit image, base64",
                    PropertyList({Property("data", kPropertyTypeString),
                                  Property("seconds", kPropertyTypeInteger, 8, 1, 120)}),
                    [this](const PropertyList& p) -> ReturnValue {
                        return ShowBitmap(p["data"].value<std::string>(), p["seconds"].value<int>());
                    });
        mcp.AddTool("self.screen.countdown", "Show a countdown. 0 cancels it",
                    PropertyList({Property("seconds", kPropertyTypeInteger, 0, 21600)}),
                    [this](const PropertyList& p) -> ReturnValue {
                        StartCountdown(p["seconds"].value<int>());
                        return true;
                    });
    }

    // 空闲时，指令由机器人自己定期去取
    void HandleCommand(const std::string& name, const cJSON* args) {
        auto text = [args](const char* key) -> std::string {
            const cJSON* item = cJSON_GetObjectItem(args, key);
            return cJSON_IsString(item) ? item->valuestring : "";
        };
        auto number = [args](const char* key, int fallback) {
            const cJSON* item = cJSON_GetObjectItem(args, key);
            return cJSON_IsNumber(item) ? item->valueint : fallback;
        };
        if (name == "self.chassis.move") {
            chassis_.Move(text("action"));
        } else if (name == "self.chassis.stop") {
            chassis_.Stop();
        } else if (name == "self.screen.show_bitmap") {
            ShowBitmap(text("data"), number("seconds", 8));
        } else if (name == "self.screen.countdown") {
            StartCountdown(number("seconds", 0));
        } else if (name == "chat.start") {  // 电脑上按了快捷键，和喊名字一样
            Application::GetInstance().WakeWordInvoke("你好小黑");
        } else if (name == "self.audio_speaker.set_volume") {
            int volume = std::clamp(number("volume", 50), number("test", 0) ? 0 : 10, 100);  // 测试时可以全静音
            Application::GetInstance().Schedule(
                [this, volume]() { GetAudioCodec()->SetOutputVolume(volume); });
        } else if (name == "chassis.power") {
            chassis_.SetPower(number("percent", 68), number("hz", 20000), number("save", 0) != 0);
        } else if (name == "chassis.test") {
            chassis_.Test(number("left", 0), number("right", 0), number("ms", 500));
        } else if (name == "chassis.calibrate") {
            chassis_.Calibrate(number("swap", 0), number("invert_left", 0),
                               number("invert_right", 0));
        } else if (name == "screen.flip") {
            FlipScreen();
        } else if (name == "wake.config") {
            // percent 1-99 越小越灵敏，也越容易误醒；ms 每次听多长；words 拼音，分号隔开。0 或空 = 默认
            {
                Settings settings("xiaohei", true);
                settings.SetInt("wake", number("percent", 0));
                settings.SetInt("wake_ms", number("ms", 3000));
                settings.SetString("wake_words", text("words"));
                settings.SetInt("wake_short", number("short", 0));  // 两个字的叫法至少几成把握
            }
            Application::GetInstance().Schedule([]() { Application::GetInstance().Reboot(); });
        } else if (name == "wake.bench") {  // on=1：只数醒了几次，不开始对话
            xiaohei_wake_bench = number("on", 1) ? 0 : -1;
        } else if (name == "wake.short") {  // 马上生效、不存，用来试；要存用 wake.config
            xiaohei_wake_short = std::clamp(number("percent", 0), 0, 99);
            pretend_talking = number("talking", 0) != 0;
        } else if (name == "wake.ear") {  // on：1 新耳朵、0 原来的；percent：几成把握算听见；keep：喊声存不存；twice：过了线再听一遍还有几成才应，0 不再听；save=1 记住，重启后还这样
            xiaohei_ear_bar = std::clamp(number("percent", xiaohei_ear_bar), 1, 99);
            xiaohei_ear_keep = number("keep", xiaohei_ear_keep) != 0;
            xiaohei_ear_twice = std::clamp(number("twice", xiaohei_ear_twice), 0, 99);
            xiaohei_ear = number("on", xiaohei_ear) != 0;
            if (number("save", 0)) {
                Settings settings("xiaohei", true);
                settings.SetInt("ear", xiaohei_ear);
                settings.SetInt("ear_bar", xiaohei_ear_bar);
                settings.SetInt("ear_keep", xiaohei_ear_keep);
                settings.SetInt("ear_twice", xiaohei_ear_twice);
            }
        } else if (name == "wake.refresh") {  // minutes：多久自动重建一次，0 不自动；model / afe：现在就重建哪部分
            if (int minutes = number("minutes", -1); minutes >= 0) {
                wake_refresh_minutes = minutes;
            }
            bool model = number("model", 0), afe = number("afe", 0);
            Application::GetInstance().Schedule([model, afe]() { RefreshWake(model, afe); });
        } else if (name == "mic.inject") {  // 只在测唤醒时用
            if (xiaohei_wake_bench >= 0) {
                static_cast<MeteredCodec*>(GetAudioCodec())->Inject(BrainLink::Fetch(text("file")));
            }
        } else if (name == "mic.filter") {  // 再滤掉多少 Hz 以下的，0 = 不加；save=1 存下来
            int hz = std::clamp(number("hz", 0), 0, 500);
            static_cast<MeteredCodec*>(GetAudioCodec())->SetFilter(hz);
            if (number("save", 0)) {
                Settings("xiaohei", true).SetInt("mic_hz", hz);
            }
        } else if (name == "cloud.config") {  // 换到云上的大脑：url 像 https://1.2.3.4:9443；url 空着就是回到家里的
            BrainLink::SetCloud(text("url"), text("token"));
            Application::GetInstance().Schedule([]() { Application::GetInstance().Reboot(); });
        } else if (name == "wifi.next") {
            BrainLink::NextNetwork();
        } else if (name == "wifi.config") {  // 测试配网没人理时会不会自己回来
            BrainLink::SetConfigTimeout(std::max(number("seconds", 120), 10));
            EnterWifiConfigMode();
        } else if (name == "mic.record") {
            static_cast<MeteredCodec*>(GetAudioCodec())->Record(number("seconds", 5));
        } else if (name == "alarm.store") {  // 接下来几天要响的，存在自己身上
            if (int now = number("now", 0); std::abs(static_cast<long long>(time(nullptr)) - now) > 1 && now > 0) {
                timeval tv = {.tv_sec = now, .tv_usec = 0};
                settimeofday(&tv, nullptr);
            }
            alarms.Store(BrainLink::Fetch(text("file")));
        } else if (name == "alarm.on") {  // 电脑在念闹钟，接下来这几秒按一下就关
            alarm_until_ = esp_timer_get_time() + number("seconds", 0) * 1000000LL;
        } else if (name == "led") {
            static_cast<StatusLight*>(GetLed())->Set(number("rgb", 0), std::clamp(number("seconds", 15), 1, 600));
        } else if (name == "button.press") {  // 测试用，和按 BOOT 键一样；after 是过多少毫秒再按
            static esp_timer_handle_t later = nullptr;
            static std::atomic<int> clicks{1};
            static XiaoheiBot* self = this;
            clicks = number("clicks", 1);
            if (later == nullptr) {
                esp_timer_create_args_t timer = {};
                timer.callback = [](void*) { Application::GetInstance().Schedule([]() { self->Press(clicks); }); };
                timer.name = "press";
                esp_timer_create(&timer, &later);
            }
            esp_timer_stop(later);
            esp_timer_start_once(later, std::max(number("after", 0), 1) * 1000LL);
        } else if (name == "device.reboot") {
            Application::GetInstance().Schedule([]() { Application::GetInstance().Reboot(); });
        } else {
            ESP_LOGW(TAG, "Unknown command: %s", name.c_str());
        }
    }

public:
    XiaoheiBot() : boot_button_(BOOT_BUTTON_GPIO) {
        InitializeDisplay();
        InitializeButtons();
        InitializeTools();
        static_cast<MeteredCodec*>(GetAudioCodec())->SetFilter(Settings("xiaohei", false).GetInt("mic_hz", 0));
        alarms.Start(
            [this](const std::string& image, int seconds) {
                last_prompt = "alarm";
                if (!image.empty()) {
                    ShowBitmap(image, seconds);
                } else if (face_ != nullptr) {
                    face_->ClearBitmap();
                }
            },
            []() { return BrainLink::Away(); });
        brain_.Start({
            .command = [this](const std::string& name, const cJSON* args) { HandleCommand(name, args); },
            .report = [this]() {
                auto m = static_cast<MeteredCodec*>(GetAudioCodec())->Take();
                if (int minutes = wake_refresh_minutes; minutes > 0 && xiaohei_wake_bench < 0 &&
                    SecondsSince(wake_built_us) > minutes * 60 && m.samples > 0 && m.level < kQuietLevel) {
                    Application::GetInstance().Schedule([]() { RefreshWake(true, true); });
                }
                taps_sent_ = taps_;
                rang_sent_ = alarms.Rang();
                return "?samples=" + std::to_string(m.samples) + "&level=" + std::to_string(m.level) +
                       "&tone=" + std::to_string(m.tone) + "&swing=" + std::to_string(m.swing) +
                       "&wakes=" + std::to_string(xiaohei_wake_bench.load()) +
                       "&heard=" + std::to_string(xiaohei_wake_last.load()) +
                       EarReport() +
                       "&volume=" + std::to_string(GetAudioCodec()->output_volume()) +
                       "&motor=" + chassis_.PinReport() + "&up=" + std::to_string(SecondsSince(0)) +
                       "&built=" + std::to_string(SecondsSince(wake_built_us)) +
                       "&build_ms=" + std::to_string(wake_build_ms.load()) +
                       "&heap=" + std::to_string(heap_caps_get_free_size(MALLOC_CAP_INTERNAL)) +
                       "&psram=" + std::to_string(heap_caps_get_free_size(MALLOC_CAP_SPIRAM)) +
                       "&reset=" + std::to_string(esp_reset_reason()) + "&prompt=" + last_prompt.load() +
                       "&alarms=" + alarms.Id() + "&cloud=" + (BrainLink::OnCloud() ? "1" : "0") + "&rang=" + rang_sent_ + "&tap=" + std::to_string(taps_sent_);
            },
            .recording = [this]() { return static_cast<MeteredCodec*>(GetAudioCodec())->TakeRecording(); },
            .clip = []() {
                bool idle = Application::GetInstance().GetDeviceState() == kDeviceStateIdle && !alarms.Ringing();
                return idle ? Ear::Get().TakeClip() : EarClip{};
            },
            .contacted = [this]() {
                taps_ &= ~taps_sent_;
                alarms.ForgetRang(rang_sent_);
                alarms.Contacted();
            },
            .busy = []() { return alarms.Ringing(); },
        });
    }

    std::string GetBoardType() override { return "xiaohei-bot"; }

    Led* GetLed() override {
        static StatusLight led(BUILTIN_LED_GPIO);
        return &led;
    }

    AudioCodec* GetAudioCodec() override {
        static MeteredCodec codec(
            AUDIO_INPUT_SAMPLE_RATE, AUDIO_OUTPUT_SAMPLE_RATE, AUDIO_I2S_SPK_GPIO_BCLK,
            AUDIO_I2S_SPK_GPIO_LRCK, AUDIO_I2S_SPK_GPIO_DOUT, AUDIO_I2S_MIC_GPIO_SCK,
            AUDIO_I2S_MIC_GPIO_WS, AUDIO_I2S_MIC_GPIO_DIN);
        return &codec;
    }

    Display* GetDisplay() override { return display_; }
};

DECLARE_BOARD(XiaoheiBot);

// ota.cc 会调用它：开机时先找大脑在哪
std::string XiaoheiOtaUrl() {
    std::string base = BrainLink::Find();
    return base.empty() ? "" : base + "/ota/";
}

// ota.cc 会调用它：大脑在云上时，去问之前先报口令
std::string XiaoheiToken() {
    std::string token = BrainLink::Token();
    return token.empty() ? "" : "Bearer " + token;
}

// websocket_protocol.cc 会调用它：连对话之前先探一下路，云断了就马上说，不干等
bool XiaoheiReach(const std::string& url) { return url.rfind("wss", 0) != 0 || BrainLink::Reach(url); }
