#include "main.h"
#include "switch_sensor_status.h"
#include "tim.h"
#include <string.h>

static uint8_t alarm_active = 0;
static uint8_t alarm_led_on = 0;
static uint32_t alarm_led_tick = 0;

// 这里只有一个取 "servo"
void switch_servo_status(char * servo_name, uint8_t val)
{
	if (strcmp(servo_name, "servo") == 0) {
		if (val) {
			__HAL_TIM_SET_COMPARE(&htim8, TIM_CHANNEL_1, 1500u);
		} else {
			__HAL_TIM_SET_COMPARE(&htim8, TIM_CHANNEL_1, 500u);
		}
	}
}

// LED_name 取 "ambient_light" "aslarm_light"
void switch_LED_status(char * LED_name, uint8_t val)
{
	if (strcmp(LED_name, "ambient_light") == 0) {
		if (val) {
			__HAL_TIM_SET_COMPARE(&htim3, TIM_CHANNEL_2, (uint32_t)(htim3.Init.Period + 1));
		} else {
			__HAL_TIM_SET_COMPARE(&htim3, TIM_CHANNEL_2, 0u);
		}
	}
	else if (strcmp(LED_name, "alarm_light") == 0) {
		if (val) {
			HAL_GPIO_WritePin(LED1_ALARM_GPIO_Port, LED1_ALARM_Pin, GPIO_PIN_RESET);
		} else {
			HAL_GPIO_WritePin(LED1_ALARM_GPIO_Port, LED1_ALARM_Pin, GPIO_PIN_SET);
		}
	}
}

// LED_name 取 "ambient_light" "aslarm_light"
void switch_LED_brightness(char * LED_name, uint8_t val)
{
	if (strcmp(LED_name, "ambient_light") == 0) {
		if (val > 100) {
			val = 100;
		}
		__HAL_TIM_SET_COMPARE(&htim3, TIM_CHANNEL_2, (uint32_t)val * 10u);
	}
	else if (strcmp(LED_name, "alarm_light") == 0) {
		if (val) {
			HAL_GPIO_WritePin(LED1_ALARM_GPIO_Port, LED1_ALARM_Pin, GPIO_PIN_RESET);
		} else {
			HAL_GPIO_WritePin(LED1_ALARM_GPIO_Port, LED1_ALARM_Pin, GPIO_PIN_SET);
		}
	}
}

// 这里只有一个取 "buzzer"
void switch_buzzer_status(char * buzzer_name, uint8_t val)
{
	if (strcmp(buzzer_name, "buzzer") == 0) {
		if (val) {
			HAL_GPIO_WritePin(BEEP_ALARM_GPIO_Port, BEEP_ALARM_Pin, GPIO_PIN_SET);
		} else {
			HAL_GPIO_WritePin(BEEP_ALARM_GPIO_Port, BEEP_ALARM_Pin, GPIO_PIN_RESET);
		}
	}
}

// 这里只有一个取 "servo"
void gear_open(char * servo_name)
{
	if (strcmp(servo_name, "servo") == 0) {
		switch_servo_status("servo", 1);   /* 抬杆 */
		HAL_Delay(5000u);                  /* 10 秒后自动落杆 */
		switch_servo_status("servo", 0);   /* 落杆 */
	}
}

// 这里只有一个取 "alarm"
void buzzer_reset(char * alarm_name)
{
	if (strcmp(alarm_name, "alarm") == 0) {
		switch_buzzer_status("buzzer", 0);
		switch_LED_status("alarm_light", 0);
	}
}

// 开报警：蜂鸣器 + 警报灯
void alarm_start(void)
{
	alarm_active = 1;
	alarm_led_on = 1;
	alarm_led_tick = HAL_GetTick();
	switch_buzzer_status("buzzer", 1);
	switch_LED_status("alarm_light", 1);
}

// 消警：蜂鸣器 + 警报灯
void alarm_stop(void)
{
	alarm_active = 0;
	alarm_led_on = 0;
	buzzer_reset("alarm");
}

// 报警灯闪烁
void alarm_led_update(void)
{
	if (alarm_active && (uint32_t)(HAL_GetTick() - alarm_led_tick) >= 200u) {
		alarm_led_tick = HAL_GetTick();
		alarm_led_on = !alarm_led_on;
		switch_LED_status("alarm_light", alarm_led_on);
	}
}

// 获取报警状态
uint8_t alarm_is_active(void)
{
	return alarm_active;
}
