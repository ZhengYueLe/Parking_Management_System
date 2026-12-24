#include "main.h"
#include "delay.h"

typedef struct {
	float temperature;
	float humid;
	uint8_t check_ok;
}DHT11_Data_TypeDef;

void Set_DHT11_DataPin_Output(void);

void Set_DHT11_DataPin_ExtiInput(void);

DHT11_Data_TypeDef DHT11_data_read(void);
