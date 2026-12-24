/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file           : main.c
  * @brief          : Main program body
  ******************************************************************************
  * @attention
  *
  * <h2><center>&copy; Copyright (c) 2026 STMicroelectronics.
  * All rights reserved.</center></h2>
  *
  * This software component is licensed by ST under BSD 3-Clause license,
  * the "License"; You may not use this file except in compliance with the
  * License. You may obtain a copy of the License at:
  *                        opensource.org/licenses/BSD-3-Clause
  *
  ******************************************************************************
  */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "main.h"
#include "adc.h"
#include "dma.h"
#include "tim.h"
#include "usart.h"
#include "gpio.h"

/* Private includes ----------------------------------------------------------*/
/* USER CODE BEGIN Includes */

#include "string.h"
#include "stdio.h"
#include "ATK_MW8266.h"
#include "cJSON.h"
#include "stdlib.h"

/* USER CODE END Includes */

/* Private typedef -----------------------------------------------------------*/
/* USER CODE BEGIN PTD */

/* USER CODE END PTD */

/* Private define ------------------------------------------------------------*/
/* USER CODE BEGIN PD */
/* USER CODE END PD */

/* Private macro -------------------------------------------------------------*/
/* USER CODE BEGIN PM */

/* USER CODE END PM */

/* Private variables ---------------------------------------------------------*/

/* USER CODE BEGIN PV */

extern uint8_t rx_buffer[RX_BUFF_SIZE]; 
extern volatile uint8_t new_sentance_arrived;
extern  uint16_t new_sentance_len;
/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
void SystemClock_Config(void);
/* USER CODE BEGIN PFP */

/* USER CODE END PFP */

/* Private user code ---------------------------------------------------------*/
/* USER CODE BEGIN 0 */

int work(void){return 1;}

int fputc(int ch,FILE* f)
{
 HAL_UART_Transmit(&huart1,(uint8_t*)&ch,1,0xFFFF);
 return ch;
}

/*
函数名：stm32_propset_process
功能：处理网关下发的属性设置
性质：回调函数
参数：
		request_id:请求id
		service_id: 服务id
		properties: 属性设置键值对(节点)，由本设备负责服务属性键值对构成的键值对(节点)，
               例如，"properties":{属性1名: 属性1值,   属性2名: 属性2值,...} 
返回值：无
*/
void stm32_propset_process( char* request_id, char* service_id,cJSON *properties)
{			
		//(1) 处理"LightMonitorControl"服务中的属性设置消息
		if (strcmp(service_id, "LightMonitorControl") == 0)
		{
				cJSON * json_item_light1Status=
								 cJSON_GetObjectItem(properties,"light1Status");
				if (json_item_light1Status != NULL)
					{
					uint8_t new_val=json_item_light1Status->valueint;
					work();
					}
				cJSON * json_item_light2Status=
								 cJSON_GetObjectItem(properties,"light2Status");
				if (json_item_light2Status != NULL)
					{
					uint8_t new_val=json_item_light2Status->valueint;
					work();
					}			 
		}
					
		//(2) STM 32向网关应答
		/*
		{"msg_type":"prop_set_rsp",   "request_id": 请求编号, "service_id": 服务名}
		*/
		
		cJSON *json_prop_set_rsp=cJSON_CreateObject();
		cJSON_AddStringToObject(json_prop_set_rsp, "msg_type", "prop_set_rsp");
		cJSON_AddStringToObject(json_prop_set_rsp, "request_id", request_id);
		cJSON_AddStringToObject(json_prop_set_rsp, "service_id", service_id);		
		char* str_stm32_to_gtw= cJSON_Print(json_prop_set_rsp);
		printf("\nSTM32 prop_set消息应答:%s\n",str_stm32_to_gtw);	
		STM32_Device_Send(str_stm32_to_gtw);//向网关发送JSON格式字符串
		cJSON_Delete(json_prop_set_rsp);//释放cJSON_CreateObject生成的字典堆内存				
		cJSON_free(str_stm32_to_gtw);	//释放cJSON_Print生成的字符串堆内存
			
}

/*
函数名：stm32_propget_process
功能：处理网关下发的属性查询
性质：回调函数
参数：
		request_id:请求id
		service_id: 服务id
		props: 查询属性键值对(节点)，由本设备负责服务属性键值对构成的键值对(节点)，
           例如："props":[属性1名,属性2名] 
返回值：无
*/
void stm32_propget_process(char* request_id,char* service_id,cJSON * props)
{
		//(1) 定义存放属性值的字典
		cJSON * json_properties=cJSON_CreateObject();					
		int propsarr_size=cJSON_GetArraySize(props);
					
		//(2) 处理由本机负责的服务属性查询
		if (strcmp(service_id,"SensorMonitorControl")==0)	    
		//如果本机对"SensorMonitorControl"服务中某些属性负有责任
		{	
				for (int i=0;i<propsarr_size;i++)         
				{
					char * prop_i_name=cJSON_GetArrayItem(props, i)->valuestring;
					double prop_i_vlaue	=0;					
					if (strcmp(prop_i_name,"sensor1Temperature")==0)
						{
							prop_i_vlaue = work();
						}
					else if (strcmp(prop_i_name,"sensor2Temperature")==0)
						{
							prop_i_vlaue = work();
						}		
					else if (strcmp(prop_i_name,"sensor1Humid")==0)
						{		
							prop_i_vlaue = work();
						}
					else if (strcmp(prop_i_name,"sensor2Humid")==0)
						{
							prop_i_vlaue = work();	
						}	
					  cJSON_AddNumberToObject(json_properties,prop_i_name,prop_i_vlaue);						
				}				
		}
			
		else if (strcmp(service_id,"LightMonitorControl")==0)	 
		//如果本机对"LightMonitorControl"服务中某些属性负有责任
		{		
				for (int i=0;i<propsarr_size;i++) 
				/*根据本机职责表json_my_duties中的"SensorMonitorControl"中的属性列表。
					读出传感器属性，对json_sensor_prop_post链表添加节点(键值对)*/
				{
					  char * prop_i_name=cJSON_GetArrayItem(props, i)->valuestring;
					  uint8_t prop_i_vlaue	=0;					
					  if (strcmp(prop_i_name,"light1Status")==0)
						{
							prop_i_vlaue=work();
						}
					  else if (strcmp(prop_i_name,"light2Status")==0)
						{
							prop_i_vlaue=work();								
						}
					  cJSON_AddBoolToObject(json_properties,prop_i_name, 
																		(cJSON_bool)prop_i_vlaue);						
				}						
		}	
			
		//(3) STM32向网关应答
		/*
			{"msg_type":"prop_get_rsp",  "request_id": 请求编号, "service_id": 服务名, 
				"properties": {属性1名: 属性1值,   属性2名: 属性2值,...} }
		*/
		cJSON * json_prop_get_rsp=cJSON_CreateObject();
		cJSON_AddStringToObject(json_prop_get_rsp,"msg_type","prop_get_rsp");
		cJSON_AddStringToObject(json_prop_get_rsp, "request_id", request_id);
		cJSON_AddStringToObject(json_prop_get_rsp, "service_id", service_id);									
		cJSON_AddItemToObject(json_prop_get_rsp, "properties", json_properties);
		char* str_stm32_to_gtw= cJSON_Print(json_prop_get_rsp);						
		printf("\nSTM32 prop_get消息应答:%s\n",str_stm32_to_gtw);					
		STM32_Device_Send(str_stm32_to_gtw);//向网关发送JSON格式字符串	
		cJSON_Delete(json_prop_get_rsp);//释放cJSON_CreateObject生成的字典堆内存
	  cJSON_free(str_stm32_to_gtw);	//释放cJSON_Print生成的字符串堆内存
}

/*
函数名：stm32_command_process
功能：处理网关下发的命令
性质：回调函数
参数：
		request_id:请求id
		service_id: 服务id
		command_name:命令名称
		paras: 命令参数字典，由本设备负责服务属性键值对构成的键值对(节点)，
           例如："paras":{参数1名: 参数1值, 参数2名: 参数2值 ...} 
返回值：无
*/

void stm32_command_process(char* request_id,char* service_id, 
								char* command_name,   cJSON *paras)
{	
		//(1) 处理"LightMonitorControl"服务中的命令
		if 	(strcmp(service_id, "LightMonitorControl") == 0)
		{
				if 	(strcmp(command_name, "LIGHT1_SWITCH") == 0)
				{ 
					cJSON * json_item_lightSwitch=
								cJSON_GetObjectItem(paras,"lightSwitch");
					int lightSwitch_val=json_item_lightSwitch->valueint;
					work();
				}
				else if 	(strcmp(command_name, "LIGHT2_SWITCH") == 0)
				{ cJSON * json_item_lightSwitch=
								cJSON_GetObjectItem(paras,"lightSwitch");
					int lightSwitch_val=json_item_lightSwitch->valueint;
					work();
				}
		}
						
		//(2) 处理"SensorMonitorControl"服务中的命令	
		else if 	(strcmp(service_id, "SensorMonitorControl") == 0)
		{
				if 	(strcmp(command_name, "SENSOR1_SWITCH") == 0)
				{ 
					cJSON * json_item_sensorSwitch=
									cJSON_GetObjectItem(paras,"sensorSwitch");
					int sensorSwitch_val=json_item_sensorSwitch->valueint;
					work();
					
				}
				else if 	(strcmp(command_name, "SENSOR2_SWITCH") == 0)
				{ 
					cJSON * json_item_sensorSwitch=
									 cJSON_GetObjectItem(paras,"sensorSwitch");
					int sensorSwitch_val=json_item_sensorSwitch->valueint;
					work();									
				}							
		}
					
		//(3) 创建命令应答JSON消息
		/*
		{"msg_type":"prop_command_rsp",   "request_id": 请求编号, "service_id": 服务名}
		*/
		cJSON * json_command_rsp=cJSON_CreateObject();
		cJSON_AddStringToObject(json_command_rsp, "msg_type","command_rsp");
		cJSON_AddStringToObject(json_command_rsp, "request_id",request_id);
		cJSON_AddStringToObject(json_command_rsp, "service_id",service_id);
		
		char* str_stm32_to_gtw= cJSON_Print(json_command_rsp);	
		printf("\nSTM32 command消息应答:%s\n",str_stm32_to_gtw); 
		STM32_Device_Send(str_stm32_to_gtw);
				//将JSON格式字符串，向网关（TCP服务器）发送	
		cJSON_Delete(json_command_rsp);
		cJSON_free(str_stm32_to_gtw);				
}


	
/*
函数：on_Received_Gateway_Message
功能：处理网关发过来的JSON字符串
调用机制：回调函数，每当STM32收到来自网关的含"{}"的
　　　　　字符串(一般是一个JSON格式的字符串)的时候，此函数被回调。
参数：
		message：STM32串口UART３收到的WIFI模组转发的云端消息
返回值：
		无
*/
void on_Received_Gateway_Message(char *message)
{
		//(1)定义指向JSON链表(字典)和JSON节点(键值对)的指针
		cJSON * json_gtw_to_stm32= cJSON_Parse(message);//	JSON链表(字典)
	
		//(2)解读消息，并处理
		if (json_gtw_to_stm32!=NULL)
		{ 
				//(2.1)解析json_gtw_to_stm32，获取"request_id"、"service_id"节点(键值对)的值	
				cJSON * json_item_requestid=
						cJSON_GetObjectItem(json_gtw_to_stm32,"request_id");			
				char *request_id=json_item_requestid->valuestring;	
				//获取"request_id"键对应的值	
				cJSON * json_item_serviceid=
								cJSON_GetObjectItem(json_gtw_to_stm32,"service_id");				
				char *service_id=json_item_serviceid->valuestring;
				//获取"service_id"键对应的值;				
				cJSON * json_item_msgtype=
								cJSON_GetObjectItem(json_gtw_to_stm32,"msg_type");			
				char * msg_type=json_item_msgtype->valuestring;
				//获取"msg_type"键对应的值;		
				
				//(2.2)根据消息类型msgtype，选择调用对应的回调函数						
				if (strcmp(msg_type, "command") == 0)
				{
					cJSON * json_item_command_name=
										cJSON_GetObjectItem(json_gtw_to_stm32,"command_name");
					char *command_name=json_item_command_name->valuestring;
					
					cJSON * json_item_paras=
										cJSON_GetObjectItem(json_gtw_to_stm32,"paras");
					stm32_command_process(request_id,service_id, command_name, json_item_paras);
					//cJSON_Delete(json_item_paras);千万不可以删除一个字典的节点,破坏堆！
					
				}
				else if(strcmp(msg_type, "prop_set") == 0)
				{
					cJSON * json_item_properties=
										cJSON_GetObjectItem(json_gtw_to_stm32,"properties");
					stm32_propset_process( request_id, service_id,json_item_properties);
				  //	cJSON_Delete(json_item_properties); 千万不可以删除一个字典的节点
				}
				else if(strcmp(msg_type, "prop_get") == 0)
				{
					cJSON * json_item_props=
										cJSON_GetObjectItem(json_gtw_to_stm32,"props");
					stm32_propget_process(request_id, service_id,json_item_props);
				}					

		//(3)消息分派，且处理完毕，释放堆中内存	 
		 cJSON_Delete(json_gtw_to_stm32);//释放cJSON_CreateObject生成的字典堆内存
		}  
}

void HAL_UARTEx_RxEventCallback(UART_HandleTypeDef *huart, uint16_t Size)
{
		if (huart->Instance == USART3)
		{
				//(1)获取触发事件类型：空闲事件或DMA传输完成事件
				uint32_t event_type = HAL_UARTEx_GetRxEventType(huart);	

				//(2)根据触发事件类型决定是否保留收到的句子		  
				if (event_type == HAL_UART_RXEVENT_IDLE)
				{
				/* 已经接收到WIFI模组完整的一句应答话(不定长句子，未达到最大值),
					 因UART接收引脚空闲状态触发的中断 */
						if (Size > 0 && Size < RX_BUFF_SIZE)
						{				
							new_sentance_len = Size;
							new_sentance_arrived = 1;	
						}						
				}
				else if (event_type == HAL_UART_RXEVENT_TC)
				{
				/* 已经收到了预设最大长度(RX_BUFFER_SIZE)的字符串(整个DMA周期完成触发
					该中断),无法确定rx_buffer中是否是一个完整的句子，直接丢弃。*/
						new_sentance_len = 0;//清空接收缓冲
						new_sentance_arrived = 0;
						memset(rx_buffer, 0, RX_BUFF_SIZE);	
				}
				
				//(3)如果收到来自网关下发的消息，回调on_Received_Gateway_Message函数
				if(   new_sentance_arrived 
					    &&(strstr((char *)(rx_buffer), "{") != NULL)
					    &&(strstr((char *)(rx_buffer), "}") != NULL)
					)
				{
						printf("收到网关JSON消息:\n%s\n\n",(char*)rx_buffer);
						on_Received_Gateway_Message((char*)rx_buffer);
						new_sentance_len = 0;//清空接收缓冲
						new_sentance_arrived = 0;
						memset(rx_buffer, 0, RX_BUFF_SIZE);	
				}
				
				//(4)重新启动下一次串口DMA接收
				HAL_UARTEx_ReceiveToIdle_DMA(&huart3, rx_buffer, RX_BUFF_SIZE);				
		}		
}

/*
函数名：stm32_property_post_to_gateway
功能：上报一次属性
参数：
		
		service_id: 服务id
		props: 上报属性键值对(节点)，由本设备负责服务属性键值对构成的键值对(节点)，
           例如："props":[属性1名,属性2名] 
返回值：无
*/
void stm32_property_post_to_gateway( char* service_id, cJSON * props  )
{
		//(1) 定义初始变量
		cJSON * json_properties=cJSON_CreateObject();
		int propsarr_size=cJSON_GetArraySize(props);
	
		//(2) 生成本机负责的服务属性上报键值对(节点)
		if (strcmp(service_id,"SensorMonitorControl")==0)	    
		//如果本机对"SensorMonitorControl"服务中某些属性负有责任
		{	
				for (int i=0;i<propsarr_size;i++)
				{
					char * prop_i_name=cJSON_GetArrayItem(props, i)->valuestring;
          double prop_i_vlaue	=0;					
					if (strcmp(prop_i_name,"sensor1Temperature")==0)
						{
					  prop_i_vlaue = work();//

						}
					else if (strcmp(prop_i_name,"sensor2Temperature")==0)
						{
					  prop_i_vlaue = work();//
						
						}		
					else if (strcmp(prop_i_name,"sensor1Humid")==0)
					  {
				
            prop_i_vlaue = work();
							
						}
					else if (strcmp(prop_i_name,"sensor2Humid")==0)
						{
						prop_i_vlaue = work();
							
						}	
           cJSON_AddNumberToObject(json_properties,prop_i_name,prop_i_vlaue);						
					}				
		}
		else if (strcmp(service_id,"LightMonitorControl")==0)	 
		//如果本机对"LightMonitorControl"服务中某些属性负有责任
		{		
				for (int i=0;i<propsarr_size;i++) 
        /*根据本机职责表json_my_duties中关于"LightMonitorControl"中的属性列表。
					读出本机负责的属性，对字典中添键值对*/
				{
					char * prop_i_name=cJSON_GetArrayItem(props, i)->valuestring;
          uint8_t prop_i_vlaue	=0;					
					if (strcmp(prop_i_name,"light1Status")==0)
					{
							prop_i_vlaue=work();
					}
					else if (strcmp(prop_i_name,"light2Status")==0)
					{
							prop_i_vlaue=work();								
					}				
          cJSON_AddBoolToObject(json_properties,prop_i_name,(cJSON_bool)prop_i_vlaue);						
				}						
		}

		//(3) 向网关提交一次属性
		/*属性提交消息结构：{ 'msg_type':"prop_post",'service_id':服务名,		
		                    "properties":{属性1名: 属性1值,属性2名: 属性2值,... }}*/
						
		cJSON * json_property_post=cJSON_CreateObject();
		cJSON_AddStringToObject(json_property_post,"msg_type","prop_post");
		cJSON_AddStringToObject(json_property_post,"service_id",service_id);
		cJSON_AddItemToObject(json_property_post,"properties",json_properties);
		char* str_stm32_to_gtw= cJSON_Print(json_property_post);
		printf("\nSTM32一次属性提交：%s\n",str_stm32_to_gtw);	
		STM32_Device_Send(str_stm32_to_gtw);
		cJSON_Delete(json_property_post);	//释放cJSON_CreateObject生成的字典堆内存				
		cJSON_free(str_stm32_to_gtw);//释放cJSON_Print生成的字符串堆内存						
} 	
/* USER CODE END 0 */

/**
  * @brief  The application entry point.
  * @retval int
  */
int main(void)
{
  /* USER CODE BEGIN 1 */

  /* USER CODE END 1 */

  /* MCU Configuration--------------------------------------------------------*/

  /* Reset of all peripherals, Initializes the Flash interface and the Systick. */
  HAL_Init();

  /* USER CODE BEGIN Init */

  /* USER CODE END Init */

  /* Configure the system clock */
  SystemClock_Config();

  /* USER CODE BEGIN SysInit */

  /* USER CODE END SysInit */

  /* Initialize all configured peripherals */
  MX_GPIO_Init();
  MX_DMA_Init();
  MX_USART1_UART_Init();
  MX_USART3_UART_Init();
  MX_ADC1_Init();
  MX_ADC3_Init();
  MX_TIM8_Init();
  MX_TIM3_Init();
  /* USER CODE BEGIN 2 */

  /* USER CODE END 2 */

  /* Infinite loop */
  /* USER CODE BEGIN WHILE */
  while (1)
  {
    /* USER CODE END WHILE */

    /* USER CODE BEGIN 3 */
  }
  /* USER CODE END 3 */
}

/**
  * @brief System Clock Configuration
  * @retval None
  */
void SystemClock_Config(void)
{
  RCC_OscInitTypeDef RCC_OscInitStruct = {0};
  RCC_ClkInitTypeDef RCC_ClkInitStruct = {0};
  RCC_PeriphCLKInitTypeDef PeriphClkInit = {0};

  /** Initializes the RCC Oscillators according to the specified parameters
  * in the RCC_OscInitTypeDef structure.
  */
  RCC_OscInitStruct.OscillatorType = RCC_OSCILLATORTYPE_HSE;
  RCC_OscInitStruct.HSEState = RCC_HSE_ON;
  RCC_OscInitStruct.HSEPredivValue = RCC_HSE_PREDIV_DIV1;
  RCC_OscInitStruct.HSIState = RCC_HSI_ON;
  RCC_OscInitStruct.PLL.PLLState = RCC_PLL_ON;
  RCC_OscInitStruct.PLL.PLLSource = RCC_PLLSOURCE_HSE;
  RCC_OscInitStruct.PLL.PLLMUL = RCC_PLL_MUL9;
  if (HAL_RCC_OscConfig(&RCC_OscInitStruct) != HAL_OK)
  {
    Error_Handler();
  }
  /** Initializes the CPU, AHB and APB buses clocks
  */
  RCC_ClkInitStruct.ClockType = RCC_CLOCKTYPE_HCLK|RCC_CLOCKTYPE_SYSCLK
                              |RCC_CLOCKTYPE_PCLK1|RCC_CLOCKTYPE_PCLK2;
  RCC_ClkInitStruct.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK;
  RCC_ClkInitStruct.AHBCLKDivider = RCC_SYSCLK_DIV1;
  RCC_ClkInitStruct.APB1CLKDivider = RCC_HCLK_DIV2;
  RCC_ClkInitStruct.APB2CLKDivider = RCC_HCLK_DIV1;

  if (HAL_RCC_ClockConfig(&RCC_ClkInitStruct, FLASH_LATENCY_2) != HAL_OK)
  {
    Error_Handler();
  }
  PeriphClkInit.PeriphClockSelection = RCC_PERIPHCLK_ADC;
  PeriphClkInit.AdcClockSelection = RCC_ADCPCLK2_DIV6;
  if (HAL_RCCEx_PeriphCLKConfig(&PeriphClkInit) != HAL_OK)
  {
    Error_Handler();
  }
}

/* USER CODE BEGIN 4 */

/* USER CODE END 4 */

/**
  * @brief  This function is executed in case of error occurrence.
  * @retval None
  */
void Error_Handler(void)
{
  /* USER CODE BEGIN Error_Handler_Debug */
  /* User can add his own implementation to report the HAL error return state */
  __disable_irq();
  while (1)
  {
  }
  /* USER CODE END Error_Handler_Debug */
}

#ifdef  USE_FULL_ASSERT
/**
  * @brief  Reports the name of the source file and the source line number
  *         where the assert_param error has occurred.
  * @param  file: pointer to the source file name
  * @param  line: assert_param error line source number
  * @retval None
  */
void assert_failed(uint8_t *file, uint32_t line)
{
  /* USER CODE BEGIN 6 */
  /* User can add his own implementation to report the file name and line number,
     ex: printf("Wrong parameters value: file %s on line %d\r\n", file, line) */
  /* USER CODE END 6 */
}
#endif /* USE_FULL_ASSERT */

/************************ (C) COPYRIGHT STMicroelectronics *****END OF FILE****/
