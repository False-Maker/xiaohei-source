#ifndef XIAOHEI_BRAIN_LINK_H_
#define XIAOHEI_BRAIN_LINK_H_

#include <cJSON.h>

#include <functional>
#include <memory>
#include <string>

#include "ear.h"

#include "http.h"

// 找到“大脑”（在家里的 Mac 上，或者在云上），并在空闲时定期去问：有没有动作要做、有没有话要说。
class BrainLink {
public:
    using CommandHandler = std::function<void(const std::string& name, const cJSON* args)>;

    // 返回大脑的地址；找不到时返回上次用过的，都没有就返回空
    static std::string Find();

    // 这个网址那头有没有人，几秒内就有结果
    static bool Reach(const std::string& url);

    // 设云上的大脑，两个都空着就是不用云。重启后生效
    static void SetCloud(const std::string& url, const std::string& token);

    // 是不是设了云上的大脑
    static bool OnCloud();

    // 现在连的是云上那台就返回它的口令，不是就返回空
    static std::string Token();

    // 从大脑下载 data/audio 里的一个文件，失败返回空
    static std::string Fetch(const std::string& name);

    // 现在是不是在“自己重启再连一次”的过程里：这时进配网不用再念一遍
    static bool Retrying();

    // 刚才有人叫它但连不上电脑：别等了，马上换个 Wi-Fi 找
    static void Hurry();

    // 换到下一个存过的 Wi-Fi，没有别的可换就返回 false
    static bool NextNetwork();

    // 配网多久没人理就重启重连，秒。测试时调短
    static void SetConfigTimeout(int seconds);

    // 电脑现在是不是联系不上：最近一次去问没问到，或者根本没连上网
    static bool Away();

    // 别等了，马上去问一次
    static void Kick();

    // 正在放的这句念完之后不接着听
    static void SkipListen();

    struct Hooks {
        CommandHandler command;
        std::function<std::string()> report;     // 每次问电脑时附带的状态，写成网址参数
        std::function<std::string()> recording;  // 录好的声音，没有就是空
        std::function<EarClip()> clip;           // 存下来的一小段喊声，这会儿不方便传或者没有就是空
        std::function<void()> contacted;         // 刚问到了，上一次 report 的内容电脑已经收到
        std::function<bool()> busy;              // 现在不能重启
    };
    void Start(Hooks hooks);

private:
    Hooks hooks_;

    void Run();
    void WatchConfigMode();
    void WatchBoot();
    void WatchNetwork(bool found);
    bool Poll(const std::string& base);

    std::unique_ptr<Http> line_;  // 连着云上时一直留着的那条线
    std::string line_base_;
};

#endif  // XIAOHEI_BRAIN_LINK_H_
