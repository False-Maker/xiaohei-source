"""对上游源码做最小改动：登记小黑这块板子、开机先找大脑、允许板子播放通知、
热点改名、唤醒词“你好小黑”。"""
import sys
from pathlib import Path

root = Path(sys.argv[1]) / "main"


def edit(name, old, new):
    f = root / name
    s = f.read_text(encoding="utf-8")
    if new in s:
        return
    if s.count(old) != 1:
        sys.exit(f"{name}：上游代码变了，找不到要改的地方：{old[:60]!r}")
    f.write_text(s.replace(old, new), encoding="utf-8")


edit("Kconfig.projbuild",
     "    config BOARD_TYPE_BREAD_COMPACT_WIFI\n",
     '    config BOARD_TYPE_XIAOHEI_BOT\n        bool "Xiaohei Bot (小黑)"\n        depends on IDF_TARGET_ESP32S3\n'
     "    config BOARD_TYPE_BREAD_COMPACT_WIFI\n")

edit("CMakeLists.txt",
     "if(CONFIG_BOARD_TYPE_BREAD_COMPACT_WIFI)\n",
     'if(CONFIG_BOARD_TYPE_XIAOHEI_BOT)\n    set(BOARD_DIR "xiaohei-bot")\n'
     "    set(BUILTIN_TEXT_FONT font_noto_sans_basic_14_1)\n"
     "    set(BUILTIN_ICON_FONT font_material_symbols_14_1)\n"
     "elseif(CONFIG_BOARD_TYPE_BREAD_COMPACT_WIFI)\n")

edit("ota.cc",
     "std::string Ota::GetCheckVersionUrl() {\n",
     "#ifdef CONFIG_BOARD_TYPE_XIAOHEI_BOT\nstd::string XiaoheiOtaUrl();\n#endif\n\n"
     "std::string Ota::GetCheckVersionUrl() {\n"
     "#ifdef CONFIG_BOARD_TYPE_XIAOHEI_BOT\n"
     "    if (std::string found = XiaoheiOtaUrl(); !found.empty()) {\n        return found;\n    }\n#endif\n")

edit("ota.cc",
     "std::string XiaoheiOtaUrl();\n#endif\n",
     "std::string XiaoheiOtaUrl();\nstd::string XiaoheiToken();\n#endif\n")
edit("ota.cc",
     '    http->SetHeader("Accept-Language", Lang::CODE);\n',
     '    http->SetHeader("Accept-Language", Lang::CODE);\n'
     "#ifdef CONFIG_BOARD_TYPE_XIAOHEI_BOT\n"
     '    if (std::string token = XiaoheiToken(); !token.empty()) {\n        http->SetHeader("Authorization", token);\n    }\n#endif\n')
edit("protocols/websocket_protocol.cc",
     '#define TAG "WS"\n',
     '#define TAG "WS"\n\nbool XiaoheiReach(const std::string& url);\n')
edit("protocols/websocket_protocol.cc",
     "    if (auto connected = websocket_->Connect(url.c_str()); !connected) {\n",
     "    if (!XiaoheiReach(url)) {\n        SetError(Lang::Strings::SERVER_NOT_CONNECTED, url);\n        return false;\n    }\n"
     "    if (auto connected = websocket_->Connect(url.c_str()); !connected) {\n")

edit("application.h",
     "    void PlaySound(const std::string_view& sound);\n",
     "    void PlaySound(const std::string_view& sound);\n"
     "    void PlayNotification(std::string audio_url) {\n"
     "        Schedule([this, url = std::move(audio_url)]() mutable { StartNotification(std::move(url), {}); });\n"
     "    }\n"
     "    void RetryActivation() {  // 等着重试的那段循环看到待机状态就会马上再试\n"
     "        Schedule([this]() { if (GetDeviceState() == kDeviceStateActivating) SetDeviceState(kDeviceStateIdle); });\n"
     "    }\n"
     "    void EndNotification() {\n"
     "        Schedule([this]() { if (GetDeviceState() == kDeviceStateNotifying) StopNotification(); });\n"
     "    }\n")
# 配网热点叫 Xiaohei-xxxx
edit("boards/common/wifi_board.cc",
     '    config.ssid_prefix = "Xiaozhi";\n',
     '    config.ssid_prefix = "Xiaohei";\n')
# 用着用着断了网，上游越找越慢，最长 5 分钟才找一次，网好了它还在歇着：改成最长 15 秒
edit("boards/common/wifi_board.cc",
     '    config.language = Lang::CODE;\n',
     '    config.language = Lang::CODE;\n    config.station_scan_max_interval_seconds = 15;\n')

# 现成的唤醒词模型里没有“小黑”，改用命令词识别（MultiNet）来听拼音。
# 阈值 1-99，越小越灵敏，也越容易误触发；这里是默认值，平时用 wake.config 指令调。
edit("../scripts/build.py",
     """    if target not in _ESP_WAKE_WORD_TARGETS | _AFE_WAKE_WORD_TARGETS:
        raise ValueError(f"Wake-word selection is not supported for target {target}")
""",
     """    if normalized == "nihaoxiaohei":
        options.extend((
            "CONFIG_USE_CUSTOM_WAKE_WORD=y",
            "CONFIG_SR_MN_CN_MULTINET7_QUANT=y",
            'CONFIG_CUSTOM_WAKE_WORD="ni hao xiao hei"',
            'CONFIG_CUSTOM_WAKE_WORD_DISPLAY="你好小黑"',
            "CONFIG_CUSTOM_WAKE_WORD_THRESHOLD=20",
        ))
        return normalized, options, [
            "CONFIG_USE_CUSTOM_WAKE_WORD", "CONFIG_SR_MN_CN_MULTINET7_QUANT"]

    if target not in _ESP_WAKE_WORD_TARGETS | _AFE_WAKE_WORD_TARGETS:
        raise ValueError(f"Wake-word selection is not supported for target {target}")
""")
edit("audio/wake_words/custom_wake_word.cc",
     '#include "assets.h"\n',
     '#include "assets.h"\n#include "settings.h"\n\n#include <algorithm>\n#include <atomic>\n')
# 唤醒的参数可以在电脑上直接调（wake.config 指令），不用重新编译；
# 测试时只数醒了几次，不真的开始对话（wake.bench 指令）。
WAKE = "audio/wake_words/custom_wake_word.cc"
edit(WAKE, "CustomWakeWord::CustomWakeWord()\n",
     "std::atomic<int> xiaohei_wake_bench{-1};\n\nCustomWakeWord::CustomWakeWord()\n")
edit(WAKE, "    multinet_ = esp_mn_handle_from_name(mn_name_);\n",
     """    {
        Settings settings("xiaohei", false);
        if (int percent = settings.GetInt("wake", 0); percent > 0) {
            threshold_ = percent / 100.0f;
        }
        duration_ = settings.GetInt("wake_ms", duration_);
        xiaohei_wake_short = settings.GetInt("wake_short", 0);
        // 用分号隔开的拼音，可以多写几种念法
        if (std::string words = settings.GetString("wake_words"); !words.empty()) {
            std::string text = commands_.empty() ? "" : commands_[0].text;
            commands_.clear();
            for (size_t from = 0; from < words.size();) {
                size_t to = std::min(words.find(';', from), words.size());
                commands_.push_back({words.substr(from, to - from), text, "wake"});
                from = to + 1;
            }
        }
        ESP_LOGI(TAG, "Threshold %.2f, window %d ms, %d phrases", threshold_, duration_, (int)commands_.size());
    }
    multinet_ = esp_mn_handle_from_name(mn_name_);
""")
edit(WAKE, "            for (int i = 0; i < mn_result->num && running_; i++) {\n",
     """            {   // 两个字的叫法容易跟别的话混，可以要求更有把握才算
                int id = mn_result->num > 0 ? mn_result->command_id[0] : 0;
                int percent = mn_result->num > 0 ? static_cast<int>(mn_result->prob[0] * 100) : 0;
                xiaohei_wake_last = id * 1000 + percent;
                if (id >= 1 && id <= static_cast<int>(commands_.size())) {
                    const std::string& words = commands_[id - 1].command;
                    if (std::count(words.begin(), words.end(), ' ') < 2) {
                        bool sure = percent >= xiaohei_wake_short;
                        if (sure && XiaoheiTalking()) {  // 自己正说着话，多半是念到了自己的名字，连着两声才算有人喊
                            static int64_t last_us = 0;
                            int64_t now = esp_timer_get_time();
                            sure = last_us != 0 && now - last_us < 2000000;
                            last_us = now;
                        }
                        if (!sure) {
                            mn_result->num = 0;
                        }
                    }
                }
            }
            if (xiaohei_wake_bench >= 0) {
                xiaohei_wake_bench += mn_result->num > 0;
                ESP_LOGI(TAG, "Bench: %s %.2f", mn_result->string, mn_result->prob[0]);
                mn_result->num = 0;
            }
            for (int i = 0; i < mn_result->num && running_; i++) {
""")
# 听名字的模型能整个重建：开久了会变迟钝，xiaohei_bot.cc 会定时调用
HEAD = "audio/wake_words/custom_wake_word.h"
edit(HEAD, "    void ParseWakenetModelConfig();\n", "    void ParseWakenetModelConfig();\n    bool BuildModel();\n")
edit(HEAD, "    void Stop();\n", "    void Stop();\n    bool Rebuild();\n")
edit(WAKE, """    multinet_ = esp_mn_handle_from_name(mn_name_);
    multinet_model_data_ = multinet_->create(mn_name_, duration_);
""", """    if (!BuildModel()) {
        return false;
    }
    xiaohei_wake = this;
#if CONFIG_SEND_WAKE_WORD_DATA
    if (!wake_word_audio_cache_.Initialize(16000 * 2)) {
        ESP_LOGW(TAG, "Wake-word audio upload disabled: PSRAM cache allocation failed");
    }
#endif
    return true;
}

bool CustomWakeWord::Rebuild() {
    std::lock_guard<std::mutex> lock(input_buffer_mutex_);
    input_buffer_.clear();
    if (multinet_model_data_ != nullptr) {
        multinet_->destroy(multinet_model_data_);
        multinet_model_data_ = nullptr;
    }
    return BuildModel();
}

int XiaoheiWakeRebuild() {
    int64_t start = esp_timer_get_time();
    if (xiaohei_wake == nullptr || !xiaohei_wake->Rebuild()) {
        return -1;
    }
    return static_cast<int>((esp_timer_get_time() - start) / 1000);
}

bool CustomWakeWord::BuildModel() {
    multinet_ = esp_mn_handle_from_name(mn_name_);
    multinet_model_data_ = multinet_->create(mn_name_, duration_);
    if (multinet_model_data_ == nullptr) {
        ESP_LOGE(TAG, "Failed to create multinet model");
        return false;
    }
""")
edit(WAKE, """    multinet_->print_active_speech_commands(multinet_model_data_);
#if CONFIG_SEND_WAKE_WORD_DATA
    if (!wake_word_audio_cache_.Initialize(16000 * 2)) {
        ESP_LOGW(TAG, "Wake-word audio upload disabled: PSRAM cache allocation failed");
    }
#endif
    return true;
""", """    multinet_->print_active_speech_commands(multinet_model_data_);
    return true;
""")
edit(WAKE, "    // Check running state inside lock to avoid TOCTOU race with Stop()\n    if (!running_) {\n",
     "    // Check running state inside lock to avoid TOCTOU race with Stop()\n    if (!running_ || multinet_model_data_ == nullptr) {\n")
edit(WAKE, "std::atomic<int> xiaohei_wake_bench{-1};\n",
     "std::atomic<int> xiaohei_wake_bench{-1};\nstd::atomic<int> xiaohei_wake_last{0};   // 最近一次听到的是第几个叫法、几成把握\n"
     "bool XiaoheiTalking();  // 在 xiaohei_bot.cc 里\n"
     "std::atomic<int> xiaohei_wake_short{0};  // 两个字的叫法至少要几成把握\nstatic CustomWakeWord* xiaohei_wake = nullptr;\n")
edit(WAKE, "#include <algorithm>\n#include <atomic>\n", "#include <esp_timer.h>\n\n#include <algorithm>\n#include <atomic>\n")

# 新耳朵（xiaohei-bot/ear.cc）：开着它就不再走命令词识别。没开、没备好，还是原来那套
edit("idf_component.yml", "  espressif/esp-sr: ==2.4.7\n",
     "  espressif/esp-sr: ==2.4.7\n  espressif/esp-tflite-micro: ==1.4.4\n  esphome/esp-micro-speech-features: ==1.2.3\n")
edit("audio/engines/afe_audio_engine.h", "kProcessingTaskStackSize = 4096;", "kProcessingTaskStackSize = 4096 * 3;")
edit(WAKE, '#include "settings.h"\n', '#include "settings.h"\n#include "boards/xiaohei-bot/ear.h"\n')
edit(WAKE, "        xiaohei_wake_short = settings.GetInt(\"wake_short\", 0);\n",
     "        xiaohei_wake_short = settings.GetInt(\"wake_short\", 0);\n"
     "        xiaohei_ear = settings.GetInt(\"ear\", 0);\n"
     "        xiaohei_ear_bar = settings.GetInt(\"ear_bar\", 90);\n"
     "        xiaohei_ear_keep = settings.GetInt(\"ear_keep\", 0);\n"
     "        xiaohei_ear_twice = settings.GetInt(\"ear_twice\", 60);\n")
edit(WAKE, "void CustomWakeWord::Start() {\n    running_ = true;\n",
     "void CustomWakeWord::Start() {\n    if (!running_) {\n        Ear::Get().Forget();\n    }\n    running_ = true;\n")
edit(WAKE, "    int chunksize = multinet_->get_samp_chunksize(multinet_model_data_);\n    while (input_buffer_.size() >= chunksize) {\n",
     """    if (xiaohei_ear == 1 && Ear::Get().Ready()) {
        const bool bench = xiaohei_wake_bench >= 0, talking = XiaoheiTalking();
        int percent = Ear::Get().Feed(input_buffer_.data(), input_buffer_.size(), xiaohei_ear_keep && !bench && !talking, !talking);   // 说着话时本来就要连着两声，不用再听一遍
#if CONFIG_SEND_WAKE_WORD_DATA
        wake_word_audio_cache_.Store(input_buffer_.data(), input_buffer_.size());
#endif
        input_buffer_.clear();
        if (percent > 0 && talking) {  // 自己正说着话，多半是念到了自己的名字，连着两声才算有人喊
            static int64_t last_us = 0;
            int64_t now = esp_timer_get_time();
            bool again = last_us != 0 && now - last_us < 2500000;
            last_us = now;
            percent = again ? percent : 0;
        }
        if (percent > 0 && running_) {  // 再听的那 0.3 秒里他按了按钮，就不算这声
            xiaohei_wake_last = 9000 + percent;  // 9 = 新耳朵听见的
            if (bench) {
                xiaohei_wake_bench++;
                return;
            }
            last_detected_wake_word_ = commands_.empty() ? "你好小黑" : commands_[0].text;
            running_ = false;
            if (wake_word_detected_callback_) {
                wake_word_detected_callback_(last_detected_wake_word_);
            }
        }
        return;
    }

    int chunksize = multinet_->get_samp_chunksize(multinet_model_data_);
    while (input_buffer_.size() >= chunksize) {
""")

# 听见名字马上响一声；连不上电脑、没有网时直接说出来（声音在 xiaohei-bot/sounds/）
APP = "application.cc"
edit(APP, '#define TAG "Application"\n',
     '#define TAG "Application"\n\nstd::string_view XiaoheiErrorSound();\nstd::string_view XiaoheiWakeSound();\n')
edit(APP, """    // Must run in the main task with the device in idle state
    audio_service_.EncodeWakeWord();
""", """    // Must run in the main task with the device in idle state
    audio_service_.EncodeWakeWord();
    audio_service_.PlaySound(XiaoheiWakeSound());
""")
edit(APP, """            Alert(Lang::Strings::ERROR, last_error_message_.c_str(), "cancel",
                  Lang::Sounds::OGG_EXCLAMATION);
""", """            Alert(Lang::Strings::ERROR, last_error_message_.c_str(), "cancel", XiaoheiErrorSound());
""")
WIFI = "boards/common/wifi_board.cc"
edit(WIFI, "static const char *TAG = \"WifiBoard\";\n", "static const char *TAG = \"WifiBoard\";\n\nstd::string_view XiaoheiConfigSound();\n")
edit(WIFI, 'hint.c_str(), "gear", Lang::Sounds::OGG_WIFICONFIG);\n', 'hint.c_str(), "gear", XiaoheiConfigSound());\n')
for sound in (Path(__file__).parent / "xiaohei-bot" / "sounds").glob("*.ogg"):
    (root / "assets" / "common" / sound.name).write_bytes(sound.read_bytes())
print("上游源码已打好补丁")
