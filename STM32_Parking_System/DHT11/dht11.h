#ifndef __DHT11_H
#define __DHT11_H

#include "main.h"

typedef struct {
	float temperature;
	float humid;
	uint8_t check_ok;
} DHT11_Data_TypeDef;

DHT11_Data_TypeDef DHT11_data_read(void);

#endif
