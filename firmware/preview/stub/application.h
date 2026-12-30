#pragma once
enum DeviceState { kDeviceStateUnknown, kDeviceStateStarting, kDeviceStateWifiConfiguring, kDeviceStateIdle, kDeviceStateConnecting, kDeviceStateListening, kDeviceStateSpeaking, kDeviceStateNotifying };
struct Application { DeviceState state = kDeviceStateListening; static Application& GetInstance() { static Application a; return a; } DeviceState GetDeviceState() { return state; } };
