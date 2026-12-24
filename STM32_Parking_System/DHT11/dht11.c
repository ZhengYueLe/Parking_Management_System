#include "dht11.h"
#include "string.h"
#include "stdio.h"
uint32_t DHT11_data_bit_time[40];
uint32_t DHT11_data_bit[40];
uint32_t last_tick = 0;
uint8_t it_counts = 0;
uint8_t bit_idx = 0;
/* 将数组中的a~b位二进制转成十进制
	输入 ({1, 0, 1, 0}, 0, 3, 1)
	输出 10
	
	输入 ({1, 0, 0, 0, 1}, 0, 3, 1)
	输出 8
	
	输入 ({1, 1, 0, 1, 1, 1}, 0, 4, -1)
	输出 27
	... 
*/
uint32_t Switch_bin_to_deci(uint32_t a[], int start, int end, int reverse) {
	uint32_t val = 0;
	if (reverse == -1) {
		for (int i = end; i >= start; i--) {
			val = (val << 1) | a[i];
		}
	} else {
	    for (int i = start; i <= end; i++) {
	        val = (val << 1) | a[i];
	    }
	}
	return val;
}

// 设置PA0为输出
void Set_DHT11_DataPin_Output(void) {
	GPIO_InitTypeDef GPIO_InitStruct = {0};
	__HAL_RCC_GPIOA_CLK_ENABLE();
	HAL_GPIO_WritePin(GPIOA, GPIO_PIN_0, GPIO_PIN_SET);
	
	GPIO_InitStruct.Pin = GPIO_PIN_0;
	GPIO_InitStruct.Mode = GPIO_MODE_OUTPUT_PP;
	GPIO_InitStruct.Pull = GPIO_NOPULL;
	GPIO_InitStruct.Speed = GPIO_SPEED_FREQ_HIGH;
	HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);
}

// 设置PA0为输入(下降沿触发中断)
void Set_DHT11_DataPin_ExtiInput(void)
{
	GPIO_InitTypeDef GPIO_InitStruct = {0};
	__HAL_RCC_GPIOA_CLK_ENABLE();

	GPIO_InitStruct.Pin = GPIO_PIN_0;
	GPIO_InitStruct.Mode = GPIO_MODE_IT_FALLING;
	GPIO_InitStruct.Pull = GPIO_NOPULL;
	HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);

	HAL_NVIC_SetPriority(EXTI0_IRQn, 0, 0);	
}

void Set_Bus_1(uint8_t t, char* s) {
	if (strcmp(s, "ms") == 0) {
		HAL_GPIO_WritePin(GPIOA, GPIO_PIN_0, GPIO_PIN_SET);
		Set_DHT11_DataPin_ExtiInput();
		delay_ms(t);
	}
	else if (strcmp(s, "us") == 0) {
		HAL_GPIO_WritePin(GPIOA, GPIO_PIN_0, GPIO_PIN_SET);
		Set_DHT11_DataPin_ExtiInput();
		delay_us(t);
	}
}

void Set_Bus_0(uint8_t t, char* s) {
	if (strcmp(s, "ms") == 0) {
		Set_DHT11_DataPin_Output();
		HAL_GPIO_WritePin(GPIOA, GPIO_PIN_0, GPIO_PIN_RESET);
		delay_ms(t);
	}
	else if (strcmp(s, "us") == 0) {
		Set_DHT11_DataPin_Output();
		HAL_GPIO_WritePin(GPIOA, GPIO_PIN_0, GPIO_PIN_RESET);
		delay_us(t);
	}
}

// 仅采集一次温湿度数据
DHT11_Data_TypeDef DHT11_data_read(void) {
	uint8_t t_int = 0;
	uint8_t t_frac = 0;
	uint8_t h_int = 0;
	uint8_t h_frac = 0;
	uint8_t checksum = 0;
	
	DHT11_Data_TypeDef DHT11_DataStructure;

	DHT11_DataStructure.humid = 0.0;
	DHT11_DataStructure.temperature = 0.0;
	DHT11_DataStructure.check_ok = 0;
	
	for (int j = 0; j < 40; j++) {
		DHT11_data_bit_time[j] = 0;
	}
	
	// 需要先把总线拉低18ms后，主机再拉高20us，然后DHT响应信号
	// 可以封装成函数
	
	Set_Bus_0(18, "ms");
	Set_Bus_1(20, "us");

	
	it_counts = 0;
	bit_idx = 0;
	last_tick = SysTick -> VAL;
	HAL_NVIC_EnableIRQ(EXTI0_IRQn);
	// ------------------------------------------------------------------------------------
	// 此时会触发中断函数42次，然后DHT11_data_bit_time[40]中存放采集时间，这就是温湿度数据
	while (it_counts < 42);
	// ------------------------------------------------------------------------------------
	
	// 得到以下数据
	// 39-32 校验和
	// 31-24 温度小数
	// 23-16 温度整数
	// 15-8  湿度小数
	// 7-0   湿度整数
	// 115-135ms是1
	// 其他为0
	t_int = Switch_bin_to_deci(DHT11_data_bit, 16, 23, 1);
	t_frac = Switch_bin_to_deci(DHT11_data_bit, 24, 31, 1);
	h_int = Switch_bin_to_deci(DHT11_data_bit, 0, 7, 1);
	h_frac = Switch_bin_to_deci(DHT11_data_bit, 8, 15, 1);
	checksum = Switch_bin_to_deci(DHT11_data_bit, 32, 39, 1);
	
	if (checksum == t_int + t_frac + h_int + h_frac) {
		DHT11_DataStructure.check_ok = 1;
		DHT11_DataStructure.humid = h_int + (float)h_frac / 10;
		DHT11_DataStructure.temperature = t_int + (float)t_frac / 10;
	}
	return DHT11_DataStructure;
}


// 不用写回调函数，直接写中断服务程序
// 采集时间
void EXTI0_IRQHandler(void) {
	// 注意首先要用宏函数清除挂起
	__HAL_GPIO_EXTI_CLEAR_IT(GPIO_PIN_0);
	uint32_t this_tick = SysTick -> VAL;
	it_counts++;
	if (it_counts >= 3) {
		// 有两种情况，last > this 和 last < this
		// 注意SysTick 是减法计数
		if (this_tick < last_tick) {
			DHT11_data_bit_time[bit_idx] = (last_tick - this_tick) / 72;
			uint32_t time = DHT11_data_bit_time[bit_idx];
			DHT11_data_bit[bit_idx] = (time >= 115 && time <= 135) ? 1 : 0;
			// 这个算出来的是采集一次的us数
		}
		else {
			DHT11_data_bit_time[bit_idx] = (SysTick->LOAD + last_tick - this_tick) / 72;
			uint32_t time = DHT11_data_bit_time[bit_idx];
			DHT11_data_bit[bit_idx] = (time >= 115 && time <= 135) ? 1 : 0;
		}
		bit_idx++;
	}
	last_tick = this_tick;
	if (it_counts == 42) {
		HAL_NVIC_DisableIRQ(EXTI0_IRQn);
	}
}


