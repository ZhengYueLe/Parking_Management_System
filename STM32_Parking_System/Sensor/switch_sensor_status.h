#include "stm32f1xx.h"

// 这里只有一个取 "servo"
void switch_servo_status(char * servo_name, uint8_t val); 

// LED_name 取 "ambient_light" "alarm_light"
void switch_LED_brightness(char * LED_name, uint8_t val);

// LED_name 取 "ambient_light" "alarm_light"
void switch_LED_status(char * LED_name, uint8_t val);

// 这里只有一个取 "buzzer"
void switch_buzzer_status(char * buzzer_name, uint8_t val); 

// 这里只有一个取 "servo"
void gear_open(char * servo_name);

// 这里只有一个取 "alarm"
void buzzer_reset(char * alarm_name);

// 开报警：蜂鸣器 + 警报灯
void alarm_start(void);

// 消警：蜂鸣器 + 警报灯
void alarm_stop(void);

// 报警灯闪烁
void alarm_led_update(void);

// 获取报警状态
uint8_t alarm_is_active(void);
