#include "brain_link.h"

#include <esp_attr.h>
#include <esp_log.h>
#include <esp_netif.h>
#include <esp_system.h>
#include <esp_timer.h>
#include <esp_wifi.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <lwip/sockets.h>
#include <ssid_manager.h>
#include <wifi_manager.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <vector>

#include "application.h"
#include "board.h"
#include "config.h"
#include "settings.h"
#include "system_info.h"

#define TAG "BrainLink"

namespace {
constexpr char kQuestion[] = "xiaohei?";
constexpr char kAnswer[] = "xiaohei!";
constexpr int kPollMs = 3000;
constexpr int kFailuresBeforeSearch = 3;
constexpr int kHopAfterMs = 60 * 1000;       // 找不到电脑多久，就换个 Wi-Fi 找
constexpr int kRestMs = 5 * 60 * 1000;       // 存过的都找了一遍还没有，歇多久再找
constexpr uint32_t kRetryMagic = 0x78680001;

// 软重启不清、断电才清：记着这次开机是不是自己重启来重连的
RTC_NOINIT_ATTR uint32_t retry_mark;
std::atomic<int> config_timeout_s{120};
std::atomic<bool> hurry{false};
std::atomic<bool> away{true};  // 开机后还没问到过，也算
std::atomic<bool> skip_listen{false};
std::atomic<int> asking_since_s{0};  // 正在等大脑回话，从开机第几秒开始等的；没在等是 0
std::atomic<TaskHandle_t> poll_task{nullptr};

int64_t NowMs() { return esp_timer_get_time() / 1000; }

std::string CurrentSsid() {
    wifi_ap_record_t ap = {};
    return esp_wifi_sta_get_ap_info(&ap) == ESP_OK ? reinterpret_cast<const char*>(ap.ssid) : "";
}

// 加密连接握手时没有时限，网刚好在那一刻断了会一直等下去。等得太离谱就重启，一分钟就能回来。
void WatchStuck(void*) {
    static int connecting = 0;
    connecting = Application::GetInstance().GetDeviceState() == kDeviceStateConnecting ? connecting + 1 : 0;
    int since = asking_since_s;
    if (connecting >= 7 || (since > 0 && NowMs() / 1000 - since > 90)) {
        ESP_LOGE(TAG, "Stuck while connecting, restart");
        esp_restart();
    }
}

struct JsonDeleter {
    void operator()(cJSON* p) const { cJSON_Delete(p); }
};
using Json = std::unique_ptr<cJSON, JsonDeleter>;

std::string Saved(const char* key) {
    Settings settings("xiaohei", false);
    return settings.GetString(key);
}

std::string LanBase(const std::string& host) {
    return "http://" + host + ":" + std::to_string(BRAIN_HTTP_PORT);
}

// 局域网使用发现服务返回的地址，云端使用已配对的 HTTPS 地址。
std::string SavedBase() {
    std::string base = Saved("base"), host = Saved("host");
    return !base.empty() ? base : host.empty() ? "" : LanBase(host);
}

// 口令只交给云上那台，别的地址一律不给
std::string TokenFor(const std::string& base) {
    return !base.empty() && base == Saved("cloud") ? Saved("cloud_token") : "";
}

std::unique_ptr<Http> Ask(const std::string& base, int timeout_ms) {
    auto http = Board::GetInstance().GetNetwork()->CreateHttp(5);
    http->SetTimeout(timeout_ms);
    http->SetHeader("Device-Id", SystemInfo::GetMacAddress().c_str());
    if (std::string token = TokenFor(base); !token.empty()) {
        http->SetHeader("Authorization", "Bearer " + token);
    }
    return http;
}

// 记下用哪个大脑，对话用的地址也跟着换，不用重启
void Use(const std::string& base) {
    if (base == Saved("base")) {
        return;
    }
    ESP_LOGI(TAG, "Brain is at %s", base.c_str());
    Settings settings("xiaohei", true);
    settings.SetString("base", base);
    Settings websocket("websocket", true);
    if (std::string token = TokenFor(base); !token.empty()) {
        websocket.SetString("url", "wss" + base.substr(5) + "/xiaozhi/v1/");
        websocket.SetString("token", token);
    } else {
        std::string host = base.substr(7, base.rfind(':') - 7);
        websocket.SetString("url", "ws://" + host + ":8000/xiaozhi/v1/");
        websocket.SetString("token", "");
    }
}

// 主动说完一句之后接着听几秒，不用再喊名字。没人说话就收线，不一直开着麦克风。
void ListenAfterNotice(int seconds) {
    auto& app = Application::GetInstance();
    skip_listen = false;
    auto wait = [&app](int ms, auto done) {
        for (int t = 0; t < ms; t += 50) {
            if (done(app.GetDeviceState())) {
                return true;
            }
            vTaskDelay(pdMS_TO_TICKS(50));
        }
        return false;
    };
    if (!wait(5000, [](DeviceState s) { return s == kDeviceStateNotifying; }) ||
        !wait(60000, [](DeviceState s) { return s != kDeviceStateNotifying; }) ||
        app.GetDeviceState() != kDeviceStateIdle || skip_listen) {
        return;  // 没放出来，或者中途被叫醒了、按掉了
    }
    app.ToggleChatState();
    if (!wait(8000, [](DeviceState s) { return s == kDeviceStateListening; })) {
        return;
    }
    // 一直没声音，听 seconds 秒就收线；听到过声音，就从最后一次有声音算起再等 10 秒，
    // 够电脑听写和想好怎么回。杂音不断时最多 40 秒。
    int deadline = seconds * 1000;
    for (int t = 0; t < std::min(deadline, 40000); t += 50) {
        if (app.GetDeviceState() != kDeviceStateListening) {
            return;
        }
        if (app.IsVoiceDetected()) {
            deadline = std::max(deadline, t + 10000);
        }
        vTaskDelay(pdMS_TO_TICKS(50));
    }
    ESP_LOGI(TAG, "Nobody answered, hang up");
    app.ToggleChatState();
}

// 在局域网里喊一声，返回答应的地址
std::string Search() {
    esp_netif_t* netif = esp_netif_get_default_netif();
    esp_netif_ip_info_t ip = {};
    if (netif == nullptr || esp_netif_get_ip_info(netif, &ip) != ESP_OK || ip.ip.addr == 0) {
        return "";
    }
    int fd = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (fd < 0) {
        return "";
    }
    int yes = 1;
    setsockopt(fd, SOL_SOCKET, SO_BROADCAST, &yes, sizeof(yes));
    timeval timeout = {.tv_sec = 0, .tv_usec = 400 * 1000};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));

    uint32_t self = ntohl(ip.ip.addr), mask = ntohl(ip.netmask.addr);
    std::vector<uint32_t> targets = {INADDR_BROADCAST, self | ~mask};
    // 手机热点常常不转发广播，但网段很小，挨个问一遍就行
    if (~mask <= 31) {
        for (uint32_t host = (self & mask) + 1; host < (self | ~mask); host++) {
            if (host != self) {
                targets.push_back(host);
            }
        }
    }

    std::string found;
    for (int attempt = 0; attempt < 3 && found.empty(); attempt++) {
        for (uint32_t target : targets) {
            sockaddr_in to = {};
            to.sin_family = AF_INET;
            to.sin_port = htons(BRAIN_DISCOVERY_PORT);
            to.sin_addr.s_addr = htonl(target);
            sendto(fd, kQuestion, strlen(kQuestion), 0, reinterpret_cast<sockaddr*>(&to),
                   sizeof(to));
        }
        char buffer[32];
        sockaddr_in from = {};
        socklen_t from_length = sizeof(from);
        int n = recvfrom(fd, buffer, sizeof(buffer), 0, reinterpret_cast<sockaddr*>(&from),
                         &from_length);
        if (n >= static_cast<int>(strlen(kAnswer)) &&
            memcmp(buffer, kAnswer, strlen(kAnswer)) == 0) {
            char text[16];
            inet_ntoa_r(from.sin_addr, text, sizeof(text));
            found = text;
        }
    }
    close(fd);
    return found;
}
}  // namespace

// 加密连接连不上时要等很久才肯放弃，所以先用这个探一下路，几秒就知道
bool BrainLink::Reach(const std::string& url) {
    size_t from = url.find("://");
    if (from == std::string::npos) {
        return false;
    }
    std::string place = url.substr(from + 3, url.find('/', from + 3) - from - 3);
    size_t colon = place.rfind(':');
    sockaddr_in to = {};
    to.sin_family = AF_INET;
    if (colon == std::string::npos || inet_aton(place.substr(0, colon).c_str(), &to.sin_addr) == 0) {
        return true;  // 不是“数字地址:端口”的写法，探不了，交给后面去连
    }
    to.sin_port = htons(atoi(place.c_str() + colon + 1));
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        return false;
    }
    fcntl(fd, F_SETFL, O_NONBLOCK);
    bool ok = connect(fd, reinterpret_cast<sockaddr*>(&to), sizeof(to)) == 0;
    if (!ok && errno == EINPROGRESS) {
        fd_set writable;
        FD_ZERO(&writable);
        FD_SET(fd, &writable);
        timeval wait = {.tv_sec = 4, .tv_usec = 0};
        int error = 0;
        socklen_t length = sizeof(error);
        ok = select(fd + 1, nullptr, &writable, nullptr, &wait) > 0 &&
             getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &length) == 0 && error == 0;
    }
    close(fd);
    return ok;
}

// 设了云上的就先找云上的；连不上再在家里喊，家里那台平时不开，是云出事时顶上用的
std::string BrainLink::Find() {
    std::string cloud = Saved("cloud"), saved = SavedBase();
    if (!cloud.empty() && Reach(cloud)) {
        Use(cloud);
        return cloud;
    }
    std::string found = Search();
    if (found.empty()) {
        ESP_LOGW(TAG, "Brain did not answer, last known: %s", saved.c_str());
        return saved;
    }
    Use(LanBase(found));
    return LanBase(found);
}

std::string BrainLink::Token() { return TokenFor(SavedBase()); }

bool BrainLink::OnCloud() { return !Saved("cloud").empty(); }

void BrainLink::SetCloud(const std::string& url, const std::string& token) {
    Settings settings("xiaohei", true);
    settings.SetString("cloud", url);
    settings.SetString("cloud_token", token);
    settings.SetString("base", "");  // 下次开机重新找
}

std::string BrainLink::Fetch(const std::string& name) {
    std::string base = SavedBase();
    auto http = Ask(base, 8000);
    if (!http->Open("GET", base + "/device/audio/" + name)) {
        return "";
    }
    std::string body = http->GetStatusCode() == 200 ? http->ReadAll() : "";
    http->Close();
    return body;
}

bool BrainLink::Retrying() { return retry_mark == kRetryMagic; }

void BrainLink::Hurry() { hurry = true; }

bool BrainLink::Away() { return away || !WifiManager::GetInstance().IsConnected(); }

void BrainLink::Kick() {
    if (TaskHandle_t task = poll_task; task != nullptr) {
        xTaskNotifyGive(task);
    }
}

void BrainLink::SkipListen() { skip_listen = true; }

void BrainLink::SetConfigTimeout(int seconds) { config_timeout_s = seconds; }

// 直接改要连的名字再断开，WifiStation 的断线重连就会连到新的那个；
// 新的连不上时，它自己会重新扫描，回到信号最强的那个。
bool BrainLink::NextNetwork() {
    static size_t next = 0;
    auto list = SsidManager::GetInstance().GetSsidList();
    std::string now = CurrentSsid();
    if (now.empty()) {
        return false;  // 正断着，WifiStation 自己在找
    }
    for (size_t k = 0; k < list.size(); k++) {
        const auto& item = list[next++ % list.size()];
        if (item.ssid == now) {
            continue;
        }
        wifi_config_t config = {};
        memcpy(config.sta.ssid, item.ssid.data(), std::min(item.ssid.size(), sizeof(config.sta.ssid)));
        memcpy(config.sta.password, item.password.data(), std::min(item.password.size(), sizeof(config.sta.password)));
        config.sta.scan_method = WIFI_ALL_CHANNEL_SCAN;
        config.sta.sort_method = WIFI_CONNECT_AP_BY_SIGNAL;
        config.sta.listen_interval = 10;
        if (esp_wifi_set_config(WIFI_IF_STA, &config) != ESP_OK) {
            return false;
        }
        ESP_LOGI(TAG, "Brain is not on %s, trying %s", now.c_str(), item.ssid.c_str());
        esp_wifi_disconnect();
        return true;
    }
    return false;
}

// 配网时一直没有手机连上来，多半不是真要配网，只是当时 Wi-Fi 没开：重启再连一次。
void BrainLink::WatchConfigMode() {
    static int64_t since = 0;
    wifi_sta_list_t phones = {};
    if (!WifiManager::GetInstance().IsConfigMode() || hooks_.busy() || SsidManager::GetInstance().GetSsidList().empty() ||
        (esp_wifi_ap_get_sta_list(&phones) == ESP_OK && phones.num > 0)) {
        since = 0;
        return;
    }
    if (since == 0) {
        since = NowMs();
    } else if (NowMs() - since > config_timeout_s * 1000) {
        ESP_LOGI(TAG, "Nobody is configuring, restart and reconnect");
        retry_mark = kRetryMagic;
        esp_restart();
    }
}

// 开机时电脑不在，上游会卡在“检查新版本”，越等越久，最长要等一个多小时才再试。
// 自己每隔几秒找一次：找到了就让它马上重试，找不到就换个 Wi-Fi 找。
void BrainLink::WatchBoot() {
    static int64_t since = 0, next = 0;
    if (Application::GetInstance().GetDeviceState() != kDeviceStateActivating || !WifiManager::GetInstance().IsConnected()) {
        since = 0;
        return;
    }
    if (since == 0) {
        since = NowMs();
        next = since + 12000;  // 电脑在的话，几秒就过去了
    }
    if (NowMs() < next) {
        return;
    }
    next = NowMs() + 5000;
    if (std::string cloud = Saved("cloud"); (cloud.empty() || !Reach(cloud)) && Search().empty()) {
        WatchNetwork(false);
        return;
    }
    ESP_LOGI(TAG, "Brain is here now, check again");
    since = 0;
    Application::GetInstance().RetryActivation();
}

// 连着网却找不到电脑：过一会儿换个存过的 Wi-Fi 找，都找过一遍就歇几分钟。
void BrainLink::WatchNetwork(bool found) {
    static int64_t lost_since = 0, rest_until = 0;
    static size_t hops = 0;
    if (found) {
        lost_since = rest_until = 0;
        hops = 0;
        hurry = false;
        return;
    }
    if (lost_since == 0) {
        lost_since = NowMs();
    }
    if (hurry.exchange(false)) {
        rest_until = 0;
        lost_since = NowMs() - kHopAfterMs;
    }
    if (NowMs() < rest_until || NowMs() - lost_since < kHopAfterMs) {
        return;
    }
    lost_since = NowMs();
    if (++hops > SsidManager::GetInstance().GetSsidList().size()) {
        hops = 0;
        rest_until = NowMs() + kRestMs;
        return;
    }
    NextNetwork();
}

void BrainLink::Start(Hooks hooks) {
    hooks_ = std::move(hooks);
    TaskHandle_t task = nullptr;
    xTaskCreate([](void* self) { static_cast<BrainLink*>(self)->Run(); }, "brain_link", 8192, this,
                2, &task);
    poll_task = task;
    esp_timer_create_args_t watch = {};
    watch.callback = WatchStuck;
    watch.name = "stuck";
    esp_timer_handle_t timer = nullptr;
    if (esp_timer_create(&watch, &timer) == ESP_OK) {
        esp_timer_start_periodic(timer, 10 * 1000 * 1000);
    }
}

void BrainLink::Run() {
    int failures = 0;
    while (true) {
        ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(kPollMs));
        WatchConfigMode();
        WatchBoot();
        if (Application::GetInstance().GetDeviceState() != kDeviceStateIdle) {
            continue;  // 正在听、正在说的时候不打扰
        }
        std::string base = failures >= kFailuresBeforeSearch ? Find() : SavedBase();
        if (!base.empty() && Poll(base)) {
            failures = 0;
            away = false;
            retry_mark = 0;
            WatchNetwork(true);
            continue;
        }
        failures++;
        away = true;
        line_.reset();
        WatchNetwork(false);
        for (int t = 0; failures > kFailuresBeforeSearch && t < 15000 && !hurry; t += 500) {
            vTaskDelay(pdMS_TO_TICKS(500));  // 电脑关着时少折腾
        }
    }
}

bool BrainLink::Poll(const std::string& base) {
    if (std::string sound = hooks_.recording(); !sound.empty()) {
        auto upload = Ask(base, 15000);
        upload->SetContent(std::move(sound));
        if (upload->Open("POST", base + "/device/mic")) {
            upload->GetStatusCode();
            upload->Close();
        }
    }
    if (EarClip clip = hooks_.clip(); clip.kind != nullptr) {  // 一次只传一段，网慢时别耽误太久
        auto upload = Ask(base, 15000);
        upload->SetContent(std::move(clip.pcm));
        if (upload->Open("POST", base + "/device/mic?kind=" + clip.kind + "&score=" + std::to_string(clip.score))) {
            upload->GetStatusCode();
            upload->Close();
        }
    }
    // 每次加密都要重新握手，费电也费时间，所以连着云上时留着这条线一直用；家里的照旧用完就断
    bool keep = !TokenFor(base).empty();
    if (!keep || line_base_ != base) {
        line_.reset();
    }
    if (line_ == nullptr) {
        if (keep && !Reach(base)) {
            return false;
        }
        line_ = Ask(base, keep ? 8000 : 4000);
        line_base_ = base;
    } else {  // 上一次用过的头已经清掉了
        line_->SetHeader("Device-Id", SystemInfo::GetMacAddress().c_str());
        line_->SetHeader("Authorization", "Bearer " + TokenFor(base));
    }
    line_->SetKeepAlive(keep);
    asking_since_s = std::max<int>(1, NowMs() / 1000);
    std::string body;
    bool ok = line_->Open("GET", base + "/device/poll" + hooks_.report()) && line_->GetStatusCode() == 200;
    if (ok) {
        body = line_->ReadAll();
    }
    asking_since_s = 0;
    if (!ok) {
        return false;
    }
    if (!keep) {
        line_.reset();
    }
    hooks_.contacted();

    Json root(cJSON_Parse(body.c_str()));
    if (root == nullptr) {
        return false;
    }
    const cJSON* command = nullptr;
    cJSON_ArrayForEach(command, cJSON_GetObjectItem(root.get(), "commands")) {
        const cJSON* name = cJSON_GetObjectItem(command, "name");
        if (cJSON_IsString(name)) {
            hooks_.command(name->valuestring, cJSON_GetObjectItem(command, "args"));
        }
    }
    const cJSON* notify = cJSON_GetObjectItem(root.get(), "notify");
    const cJSON* audio_url = cJSON_GetObjectItem(notify, "audio_url");
    if (cJSON_IsString(audio_url)) {
        Application::GetInstance().PlayNotification(audio_url->valuestring);
        const cJSON* listen = cJSON_GetObjectItem(notify, "listen");
        if (cJSON_IsNumber(listen) && listen->valueint > 0) {
            ListenAfterNotice(std::min(listen->valueint, 30));
        }
    }
    return true;
}
