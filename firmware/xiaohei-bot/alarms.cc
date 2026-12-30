#include "alarms.h"

#include <esp_log.h>
#include <esp_partition.h>
#include <esp_rom_crc.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include <algorithm>
#include <cstddef>
#include <cstring>
#include <ctime>
#include <vector>

#include "application.h"
#include "assets/lang_config.h"
#include "settings.h"

#define TAG "Alarms"

namespace {
constexpr size_t kRoom = 512 * 1024;  // 用 assets 分区的最后这一段，前面 3MB 才是模型和字体
constexpr size_t kSector = 4096;
constexpr uint32_t kGrace = 10;       // 到点后等电脑这么多秒，它没来才自己念
constexpr uint32_t kTooLate = 600;    // 晚了这么多秒就不念了，等电脑来说
constexpr int kEvery = 60;            // 闹钟没人理，隔多少秒再喊

struct Header {
    char magic[4];
    uint32_t size;   // 整包多大
    uint32_t crc;    // 从 count 开始到最后
    uint32_t count;
};

struct Entry {
    uint32_t when;  // 本地时间，和机器人的钟一样
    uint16_t times;
    char id[6];
    uint32_t image_at, image_size;
    uint32_t sound_at, sound_size;
};
static_assert(sizeof(Header) == 16 && sizeof(Entry) == 28);

const esp_partition_t* Partition() {
    static const esp_partition_t* p =
        esp_partition_find_first(ESP_PARTITION_TYPE_ANY, ESP_PARTITION_SUBTYPE_ANY, "assets");
    return p;
}

bool Valid(const std::string& pack) {
    Header h;
    if (pack.size() < sizeof(h)) {
        return false;
    }
    std::memcpy(&h, pack.data(), sizeof(h));
    constexpr size_t body = offsetof(Header, count);
    if (std::memcmp(h.magic, "XHA1", 4) != 0 || h.size != pack.size() ||
        pack.size() < sizeof(h) + h.count * sizeof(Entry) || h.count > 64 ||
        esp_rom_crc32_le(0, reinterpret_cast<const uint8_t*>(pack.data()) + body, pack.size() - body) != h.crc) {
        return false;
    }
    return true;
}

std::string Part(const std::string& pack, uint32_t at, uint32_t size) {
    return at <= pack.size() && size <= pack.size() - at ? pack.substr(at, size) : "";
}

uint32_t Now() {
    time_t t = time(nullptr);
    return t > 1700000000 ? static_cast<uint32_t>(t) : 0;  // 还没对过时间
}
}  // namespace

void Alarms::Start(ShowHandler show, std::function<bool()> away) {
    show_ = std::move(show);
    away_ = std::move(away);
    Load();
    xTaskCreate([](void* self) { static_cast<Alarms*>(self)->Run(); }, "alarms", 4096, this, 2, nullptr);
}

void Alarms::Load() {
    {
        Settings settings("xiaohei", false);
        rang_ = settings.GetString("rang");
        done_until_ = static_cast<uint32_t>(settings.GetInt("rang_at", 0));
    }
    const auto* p = Partition();
    Header h = {};
    if (p == nullptr || p->size < kRoom || esp_partition_read(p, p->size - kRoom, &h, sizeof(h)) != ESP_OK ||
        std::memcmp(h.magic, "XHA1", 4) != 0 || h.size < sizeof(h) || h.size > kRoom) {
        return;
    }
    std::string pack(h.size, '\0');
    if (esp_partition_read(p, p->size - kRoom, pack.data(), pack.size()) == ESP_OK && Valid(pack)) {
        pack_ = std::move(pack);
        ESP_LOGI(TAG, "%lu alarms kept", static_cast<unsigned long>(h.count));
    }
}

bool Alarms::Store(const std::string& pack) {
    const auto* p = Partition();
    if (p == nullptr || p->size < kRoom || pack.size() > kRoom || !Valid(pack)) {
        ESP_LOGW(TAG, "Bad alarm pack, %u bytes", static_cast<unsigned>(pack.size()));
        return false;
    }
    size_t start = p->size - kRoom, room = (pack.size() + kSector - 1) / kSector * kSector;
    // 开头那段最后写：中途断电，开机时就当没有，不会读到半包
    size_t head = std::min(pack.size(), kSector);
    if (esp_partition_erase_range(p, start, room) != ESP_OK ||
        (pack.size() > head && esp_partition_write(p, start + head, pack.data() + head, pack.size() - head) != ESP_OK) ||
        esp_partition_write(p, start, pack.data(), head) != ESP_OK) {
        ESP_LOGE(TAG, "Failed to write alarms");
        return false;
    }
    std::lock_guard<std::mutex> lock(mutex_);
    pack_ = pack;
    return true;
}

std::string Alarms::Id() {
    std::lock_guard<std::mutex> lock(mutex_);
    Header h = {};
    if (pack_.size() >= sizeof(h)) {
        std::memcpy(&h, pack_.data(), sizeof(h));
    }
    if (h.count == 0) {
        return "0";
    }
    char text[9];
    snprintf(text, sizeof(text), "%08lx", static_cast<unsigned long>(h.crc));
    return text;
}

std::string Alarms::Rang() {
    std::lock_guard<std::mutex> lock(mutex_);
    return rang_;
}

void Alarms::ForgetRang(const std::string& told) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (told.empty() || rang_.compare(0, told.size(), told) != 0) {
        return;
    }
    rang_.erase(0, told.size());
    if (!rang_.empty() && rang_[0] == ',') {
        rang_.erase(0, 1);
    }
    Settings("xiaohei", true).SetString("rang", rang_);
}

void Alarms::Contacted() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (uint32_t now = Now(); now > 2) {
        done_until_ = std::max(done_until_, now - 2);  // 电脑每秒看一次有没有到点的，留一点余量
    }
}

bool Alarms::Stop() {
    if (!ringing_.exchange(false)) {
        return false;
    }
    Application::GetInstance().Schedule([this]() {
        auto& audio = Application::GetInstance().GetAudioService();
        for (int i = 0; i < 50 && playing_; i++) {  // 还没念完的也不念了
            audio.ResetDecoder();
            vTaskDelay(pdMS_TO_TICKS(20));
        }
        audio.ResetDecoder();
    });
    show_("", 0);
    return true;
}

void Alarms::Run() {
    while (true) {
        vTaskDelay(pdMS_TO_TICKS(1000));
        Tick();
    }
}

void Alarms::Tick() {
    uint32_t now = Now();
    auto state = Application::GetInstance().GetDeviceState();
    if (now == 0 || (state != kDeviceStateIdle && state != kDeviceStateWifiConfiguring && state != kDeviceStateStarting &&
                     state != kDeviceStateActivating) ||
        esp_timer_get_time() < 15 * 1000000LL || !away_()) {
        return;
    }
    Entry due = {};
    std::string image, sound;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        Header h = {};
        if (pack_.size() < sizeof(h)) {
            return;
        }
        std::memcpy(&h, pack_.data(), sizeof(h));
        for (uint32_t i = 0; i < h.count && due.when == 0; i++) {
            Entry e;
            std::memcpy(&e, pack_.data() + sizeof(h) + i * sizeof(e), sizeof(e));
            if (e.when > done_until_ && now >= e.when + kGrace && now < e.when + kTooLate) {
                due = e;
            }
        }
        if (due.when == 0) {
            return;
        }
        image = Part(pack_, due.image_at, due.image_size);
        sound = Part(pack_, due.sound_at, due.sound_size);
        // 先记下再响：响到一半重启，也不会从头再来
        std::string id(due.id, strnlen(due.id, sizeof(due.id)));
        rang_ += (rang_.empty() ? "" : ",") + id + "-" + std::to_string(due.when);
        if (rang_.size() > 400) {
            rang_.erase(0, rang_.find(',') + 1);
        }
        done_until_ = due.when;  // 包里按时间排好了，同一秒的电脑会错开一秒
        Settings settings("xiaohei", true);
        settings.SetString("rang", rang_);
        settings.SetInt("rang_at", static_cast<int32_t>(done_until_));
    }
    ESP_LOGI(TAG, "Mac is away, ring by myself");
    Ring(image, sound, std::max<int>(due.times, 1));
}

void Alarms::Ring(const std::string& image, const std::string& sound, int times) {
    auto& app = Application::GetInstance();
    ringing_ = true;
    for (int n = 0; n < times && ringing_; n++) {
        show_(image, kEvery);
        playing_ = true;
        app.GetAudioService().PlaySound(Lang::Sounds::OGG_POPUP);
        app.GetAudioService().PlaySound(sound);
        playing_ = false;
        for (int t = 0; t < kEvery * 10 && ringing_ && n + 1 < times; t++) {
            vTaskDelay(pdMS_TO_TICKS(100));
        }
        for (int t = 0; t < 80 && ringing_ && n + 1 == times; t++) {
            vTaskDelay(pdMS_TO_TICKS(100));  // 最后一遍念完之前，按一下也算关
        }
    }
    ringing_ = false;
}
