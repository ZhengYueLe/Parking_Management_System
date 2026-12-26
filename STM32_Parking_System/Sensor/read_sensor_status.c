#include "main.h"
#include "read_sensor_status.h"
#include "tim.h"
#include "adc.h"
#include "dht11.h"
#include "stdio.h"
#include <string.h>

/* 板载光敏 LS1：默认按"越亮电压越低"处理，实测方向相反时改成 0 */
#define LIGHT_PERCENT_INVERT 1

static uint16_t sensor_adc_read_avg(ADC_HandleTypeDef *hadc, uint8_t times)
{
	uint32_t sum = 0;
	if (times == 0) times = 1;
	for (uint8_t i = 0; i < times; i++) {
		HAL_ADC_Start(hadc);
		if (HAL_ADC_PollForConversion(hadc, 10) == HAL_OK) {
			sum += HAL_ADC_GetValue(hadc);
		}
		HAL_ADC_Stop(hadc);
	}
	return (uint16_t)(sum / times);
}

static DHT11_Data_TypeDef dht11_cache = {0, 0, 0};
static uint32_t dht11_last_tick = 0;
static uint8_t dht11_has_value = 0;

static DHT11_Data_TypeDef *dht11_get_cache(void)
{
	uint32_t now = HAL_GetTick();
	if (!dht11_has_value || (uint32_t)(now - dht11_last_tick) >= 2000u) {
		DHT11_Data_TypeDef data = DHT11_data_read();
		if (data.check_ok) {
			dht11_cache = data;
			dht11_has_value = 1;
		}
		dht11_last_tick = HAL_GetTick();
	}
	return &dht11_cache;
}

// LED_name 取 "ambient_light" "alarm_light"
uint8_t read_LED_status(char * LED_name)
{
	if (strcmp(LED_name, "ambient_light") == 0) {
		if (__HAL_TIM_GET_COMPARE(&htim3, TIM_CHANNEL_2) > 0) {
			return 1;
		} else {
			return 0;
		}
	}
	if (strcmp(LED_name, "alarm_light") == 0) {
		if (HAL_GPIO_ReadPin(LED1_ALARM_GPIO_Port, LED1_ALARM_Pin) == GPIO_PIN_RESET) {
			return 1;
		} else {
			return 0;
		}
	}
	return 0;
}

// LED_name 取 "ambient_light" "alarm_light"
uint8_t read_LED_brightness(char * LED_name)
{
	if (strcmp(LED_name, "ambient_light") == 0) {
		uint32_t ccr = __HAL_TIM_GET_COMPARE(&htim3, TIM_CHANNEL_2);
		uint32_t full = (uint32_t)htim3.Init.Period + 1;
		uint32_t pct = (ccr * 100u) / full;
		if (pct > 100u) pct = 100u;
		return (uint8_t)pct;
	}
	if (strcmp(LED_name, "alarm_light") == 0) {
		if (read_LED_status("alarm_light")) {
			return 100;
		} else {
			return 0;
		}
	}
	return 0;
}

// 这里只有一个取 "servo"
uint8_t read_servo_status(char * servo_name)
{
	if (strcmp(servo_name, "servo") == 0) {
		if (__HAL_TIM_GET_COMPARE(&htim8, TIM_CHANNEL_1) >= 1000u) {
			return 1;
		} else {
			return 0;
		}
	}
	return 0;
}

// 这里只有一个取 "smoke"
uint8_t read_smoke_status(char * smoke_name)
{
	if (strcmp(smoke_name, "smoke") == 0) {
		if (HAL_GPIO_ReadPin(GPIOC, GPIO_PIN_1) == GPIO_PIN_RESET) {
			return 1;
		} else {
			return 0;
		}
	}
	return 0;
}

// 这里只有一个取 "dht11"
float read_DHT11_temperature(char * DHT11_name)
{
	if (strcmp(DHT11_name, "dht11") == 0) {
		float temperature = dht11_get_cache() -> temperature;
		printf("温度:%f", temperature);
		return dht11_get_cache()->temperature;
	}
	return 0.0f;
}

// 这里只有一个取 "dht11"
uint8_t read_DHT11_humid(char * DHT11_name)
{
	if (strcmp(DHT11_name, "dht11") == 0) {
		uint8_t humid = dht11_get_cache() -> humid;
		printf("湿度:%d", humid);
		return (uint8_t)dht11_get_cache()->humid;
	}
	return 0;
}

// 这里只有一个取 "flame"
uint8_t read_flame_status(char * flame_name)
{
	if (strcmp(flame_name, "flame") == 0) {
		if (HAL_GPIO_ReadPin(GPIOC, GPIO_PIN_0) == GPIO_PIN_SET) {
			return 1;
		} else {
			return 0;
		}
	}
	return 0;
}

// 这里只有一个取 "buzzer"
uint8_t read_buzzer_status(char * buzzer_name)
{
	if (strcmp(buzzer_name, "buzzer") == 0) {
		if (HAL_GPIO_ReadPin(BEEP_ALARM_GPIO_Port, BEEP_ALARM_Pin) == GPIO_PIN_SET) {
			return 1;
		} else {
			return 0;
		}
	}
	return 0;
}

// 这里只有一个取 "light_sensor"
uint8_t read_light_percent(char * light_sensor)
{
	uint16_t raw;
	uint32_t pct;
	if (strcmp(light_sensor, "light_sensor") == 0) {
		raw = sensor_adc_read_avg(&hadc3, 8);
#if LIGHT_PERCENT_INVERT
		pct = ((uint32_t)(4095u - raw) * 100u) / 4095u;
#else
		pct = ((uint32_t)raw * 100u) / 4095u;
#endif
		if (pct > 100u) pct = 100u;
		return (uint8_t)pct;
	}
	return 0;
}
