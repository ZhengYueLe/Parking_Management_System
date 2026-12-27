#include "dht11.h"
#include "delay.h"

#define DHT11_PORT DHT11_DQ_GPIO_Port
#define DHT11_PIN  DHT11_DQ_Pin

static void DHT11_DQ_Output(void)
{
	GPIO_InitTypeDef GPIO_InitStruct = {0};
	GPIO_InitStruct.Pin = DHT11_PIN;
	GPIO_InitStruct.Mode = GPIO_MODE_OUTPUT_PP;
	GPIO_InitStruct.Pull = GPIO_NOPULL;
	GPIO_InitStruct.Speed = GPIO_SPEED_FREQ_HIGH;
	HAL_GPIO_Init(DHT11_PORT, &GPIO_InitStruct);
}

static void DHT11_DQ_Input(void)
{
	GPIO_InitTypeDef GPIO_InitStruct = {0};
	GPIO_InitStruct.Pin = DHT11_PIN;
	GPIO_InitStruct.Mode = GPIO_MODE_INPUT;
	GPIO_InitStruct.Pull = GPIO_PULLUP;
	HAL_GPIO_Init(DHT11_PORT, &GPIO_InitStruct);
}

static uint8_t DHT11_Read_DQ(void)
{
	if (HAL_GPIO_ReadPin(DHT11_PORT, DHT11_PIN) == GPIO_PIN_SET) {
		return 1;
	} else {
		return 0;
	}
}

/* 等待引脚离开 level 电平；返回 1 表示已离开，0 表示超时（单位 us） */
static uint8_t DHT11_Wait_Level(uint8_t level, uint16_t timeout_us)
{
	while (DHT11_Read_DQ() == level) {
		if (timeout_us == 0) return 0;
		delay_us(1);
		timeout_us--;
	}
	return 1;
}

DHT11_Data_TypeDef DHT11_data_read(void)
{
	DHT11_Data_TypeDef data = {0, 0, 0};
	uint8_t raw[5] = {0, 0, 0, 0, 0};
	uint8_t i, j;

	/* 主机拉低 18ms，再拉高 30us，然后释放总线 */
	DHT11_DQ_Output();
	HAL_GPIO_WritePin(DHT11_PORT, DHT11_PIN, GPIO_PIN_RESET);
	delay_ms(18);
	HAL_GPIO_WritePin(DHT11_PORT, DHT11_PIN, GPIO_PIN_SET);
	delay_us(30);
	DHT11_DQ_Input();

	/* 等待 DHT11 应答：80us 低电平 + 80us 高电平 */
	if (!DHT11_Wait_Level(1, 100)) return data;
	if (!DHT11_Wait_Level(0, 100)) return data;
	if (!DHT11_Wait_Level(1, 100)) return data;

	/* 读取 40 位数据：每位以 50us 低电平开始，随后高电平 26~28us 为 0，70us 为 1 */
	for (i = 0; i < 5; i++) {
		for (j = 0; j < 8; j++) {
			if (!DHT11_Wait_Level(0, 100)) return data;
			delay_us(40);
			raw[i] <<= 1;
			if (DHT11_Read_DQ()) {
				raw[i] |= 1;
				if (!DHT11_Wait_Level(1, 100)) return data;
			}
		}
	}

	/* 校验：前 4 字节之和的低 8 位应等于第 5 字节 */
	if (raw[4] != (uint8_t)(raw[0] + raw[1] + raw[2] + raw[3])) {
		return data;
	}

	data.humid = raw[0] + (float)raw[1] / 10.0f;
	data.temperature = raw[2] + (float)raw[3] / 10.0f;
	data.check_ok = 1;
	return data;
}
