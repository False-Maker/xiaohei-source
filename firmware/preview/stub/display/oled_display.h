// 预览用的替身：只保留 face_display 需要的接口
#pragma once
#include <lvgl.h>
#include <cstdint>
class OledDisplay {
public:
    virtual ~OledDisplay() = default;
    virtual void SetupUI() {}
    virtual bool SetEmotion(const char*) { return true; }
};
struct DisplayLockGuard { explicit DisplayLockGuard(OledDisplay*) {} };
