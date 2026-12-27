#include "stm32f1xx.h"

uint8_t read_LED_status(char * LED_name); // LED_name 取 "ambient_light" "alarm_light"
uint8_t read_LED_brightness(char * LED_name); // LED_name 取 "ambient_light" "alarm_light"

uint8_t read_servo_status(char * servo_name); // 这里只有一个取 "servo"

uint8_t read_smoke_status(char * smoke_name); // 这里只有一个取 "smoke"

float read_DHT11_temperature(char * DHT11_name); // 这里只有一个取 "dht11"

uint8_t read_DHT11_humid(char * DHT11_name); // 这里只有一个取 "dht11"

uint8_t read_flame_status(char * flame_name); // 这里只有一个取 "flame"

uint8_t read_buzzer_status(char * buzzer_name); // 这里只有一个取 "buzzer"

uint8_t read_light_percent(char * light_sensor); // 这里只有一个取 "light_sensor"
