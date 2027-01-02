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
#include "duties_tool.h"
#include "read_sensor_status.h"
#include "switch_sensor_status.h"
#include "delay.h"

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
volatile uint8_t exti_flame_event = 0;
volatile uint8_t exti_smoke_event = 0;
volatile uint8_t exti_key0_event = 0;
volatile uint8_t exti_key1_event = 0;
volatile uint8_t exti_key2_event = 0;
volatile uint8_t gear_open_event = 0;
static uint8_t key2_alarm_latched = 0;
static uint32_t last_report_tick = 0;
volatile uint32_t immediate_report_mask = 0u;
/* 非阻塞抬杆状态：每次只抬一次，禁止在抬杆期间重复触发 */
static uint8_t gear_is_open = 0;
static uint32_t gear_close_due_tick = 0;
static uint32_t gear_last_change_tick = 0;
#define GEAR_OPEN_HOLD_MS 2000u
#define GEAR_REOPEN_COOLDOWN_MS 3000u
static uint8_t alarm_report_left = 0;
static uint32_t alarm_report_due = 0;
static const int alarm_report_idx[3] = {1, 2, 6};  /* fire / smoke / alarm */
/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
void SystemClock_Config(void);
/* USER CODE BEGIN PFP */

/* USER CODE END PFP */

/* Private user code ---------------------------------------------------------*/
/* USER CODE BEGIN 0 */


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
					
		//STM 32向网关应答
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
		if (strcmp(service_id,"LightMonitorControl")==0)
		{
				for (int i=0;i<propsarr_size;i++)
				{
					cJSON * item=cJSON_GetArrayItem(props, i);
					if (item==NULL || item->valuestring==NULL) continue;
					char * prop_i_name=item->valuestring;
					double prop_i_vlaue=0;
					if (strcmp(prop_i_name,"lightStatus")==0)
					{
						prop_i_vlaue=read_LED_status("ambient_light");
					}
					else if (strcmp(prop_i_name,"lightBrightness")==0)
					{
						prop_i_vlaue=read_LED_brightness("ambient_light");
					}
					else
					{
						continue;
					}
					cJSON_AddNumberToObject(json_properties,prop_i_name,prop_i_vlaue);
				}
		}

		else if (strcmp(service_id,"FireMonitorControl")==0)
		{
				for (int i=0;i<propsarr_size;i++)
				{
					cJSON * item=cJSON_GetArrayItem(props, i);
					if (item==NULL || item->valuestring==NULL) continue;
					char * prop_i_name=item->valuestring;
					uint8_t prop_i_vlaue=0;
					if (strcmp(prop_i_name,"fireStatus")==0)
					{
						prop_i_vlaue=read_flame_status("flame");
					}
					else
					{
						continue;
					}
					cJSON_AddBoolToObject(json_properties,prop_i_name,(cJSON_bool)prop_i_vlaue);
				}
		}

		else if (strcmp(service_id,"SmokeMonitorControl")==0)
		{
				for (int i=0;i<propsarr_size;i++)
				{
					cJSON * item=cJSON_GetArrayItem(props, i);
					if (item==NULL || item->valuestring==NULL) continue;
					char * prop_i_name=item->valuestring;
					uint8_t prop_i_vlaue=0;
					if (strcmp(prop_i_name,"smokeStatus")==0)
					{
						prop_i_vlaue=read_smoke_status("smoke");
					}
					else
					{
						continue;
					}
					cJSON_AddBoolToObject(json_properties,prop_i_name,(cJSON_bool)prop_i_vlaue);
				}
		}

		else if (strcmp(service_id,"VehicleAccessMonitorControl")==0)
		{
				for (int i=0;i<propsarr_size;i++)
				{
					cJSON * item=cJSON_GetArrayItem(props, i);
					if (item==NULL || item->valuestring==NULL) continue;
					char * prop_i_name=item->valuestring;
					uint8_t prop_i_vlaue=0;
					if (strcmp(prop_i_name,"gateStatus")==0)
					{
						prop_i_vlaue=read_servo_status("servo");
					}
					else
					{
						continue;
					}
					cJSON_AddBoolToObject(json_properties,prop_i_name,(cJSON_bool)prop_i_vlaue);
				}
		}

		else if (strcmp(service_id,"EnvironmentMonitorControl")==0)
		{
				for (int i=0;i<propsarr_size;i++)
				{
					cJSON * item=cJSON_GetArrayItem(props, i);
					if (item==NULL || item->valuestring==NULL) continue;
					char * prop_i_name=item->valuestring;
					double prop_i_vlaue=0;
					if (strcmp(prop_i_name,"temperature")==0)
					{
						prop_i_vlaue=read_DHT11_temperature("dht11");
					}
					else if (strcmp(prop_i_name,"humid")==0)
					{
						prop_i_vlaue=read_DHT11_humid("dht11");
					}
					else if (strcmp(prop_i_name,"ambientLight")==0)
					{
						prop_i_vlaue=read_light_percent("light_sensor");
					}
					else
					{
						continue;
					}
					cJSON_AddNumberToObject(json_properties,prop_i_name,prop_i_vlaue);
				}
		}

		else if (strcmp(service_id,"AlarmMonitorControl")==0)
		{
				for (int i=0;i<propsarr_size;i++)
				{
					cJSON * item=cJSON_GetArrayItem(props, i);
					if (item==NULL || item->valuestring==NULL) continue;
					char * prop_i_name=item->valuestring;
					uint8_t prop_i_vlaue=0;
					if (strcmp(prop_i_name,"alarmActive")==0)
					{
						prop_i_vlaue=read_buzzer_status("buzzer");
					}
					else
					{
						continue;
					}
					cJSON_AddBoolToObject(json_properties,prop_i_name,(cJSON_bool)prop_i_vlaue);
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
		cJSON_free(str_stm32_to_gtw);//释放cJSON_Print生成的字符串堆内存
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
		if 	(strcmp(service_id, "LightMonitorControl") == 0) {
			if 	(strcmp(command_name, "LIGHT_SWITCH") == 0) { 
				cJSON * json_item_lightSwitch=cJSON_GetObjectItem(paras,"switch");
				int lightSwitch_val=json_item_lightSwitch->valueint;
				switch_LED_status("ambient_light", lightSwitch_val);
				immediate_report_mask |= (1u << 0);
			}
			else if (strcmp(command_name, "LIGHT_SWITCH_BRIGHTNESS") == 0){ 
				cJSON * json_item_lightSwitch=cJSON_GetObjectItem(paras,"brightness");
				int lightSwitch_val=json_item_lightSwitch->valueint;
				switch_LED_brightness("ambient_light", lightSwitch_val);
				immediate_report_mask |= (1u << 0);
			}
		}
						
		//(2) 处理"VehicleAccessMonitorControl"服务中的命令	
		else if (strcmp(service_id, "VehicleAccessMonitorControl") == 0) {
			if 	(strcmp(command_name, "GEAR_OPEN") == 0) { 
				gear_open_event = 1;
				
			}
		}
		
		else if (strcmp(service_id, "AlarmMonitorControl") == 0) {
			if 	(strcmp(command_name, "ALARM_RESET") == 0) { 
				buzzer_reset("alarm");
				immediate_report_mask |= (1u << 1) | (1u << 2) | (1u << 6);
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
		STM32_Device_Send(str_stm32_to_gtw);  // 本地测试先不发送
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
void stm32_property_post_to_gateway(const char* service_id, cJSON * props  )
{
		//(1) 定义初始变量
		cJSON * json_properties=cJSON_CreateObject();
		int propsarr_size=cJSON_GetArraySize(props);
	
		//(2) 生成本机负责的服务属性上报键值对(节点)
	
		// 如果负责照明灯监控里面的某些属性
		if (strcmp(service_id,"LightMonitorControl")==0) {	
			for (int i=0;i<propsarr_size;i++) {
				char * prop_i_name=cJSON_GetArrayItem(props, i)->valuestring;
				double prop_i_vlaue	=0;					
				if (strcmp(prop_i_name,"lightStatus")==0) {
					prop_i_vlaue = read_LED_status("ambient_light"); // 调用read_LED_status获取传感器状态
				} else if (strcmp(prop_i_name,"lightBrightness")==0) {
					prop_i_vlaue = read_LED_brightness("ambient_light"); // 调用read_LED_brightness获取传感器状态
				}
				cJSON_AddNumberToObject(json_properties,prop_i_name,prop_i_vlaue);						
			}				
		}
		
		// 如果负责火焰监控里面的某些属性
		else if (strcmp(service_id,"FireMonitorControl")==0) {		
				for (int i=0;i<propsarr_size;i++) 
				{
					char * prop_i_name=cJSON_GetArrayItem(props, i)->valuestring;
					uint8_t prop_i_vlaue=0;					
					if (strcmp(prop_i_name,"fireStatus")==0) {
						prop_i_vlaue=read_flame_status("flame"); // 调用read_flame_status获取传感器状态
					}
          cJSON_AddBoolToObject(json_properties,prop_i_name,(cJSON_bool)prop_i_vlaue);						
				}						
		} 
		
		// 如果负责烟雾监控里面的某些属性
		else if (strcmp(service_id,"SmokeMonitorControl")==0)	 {		
			for (int i=0;i<propsarr_size;i++) {
				char * prop_i_name=cJSON_GetArrayItem(props, i)->valuestring;
				uint8_t prop_i_vlaue=0;					
				if (strcmp(prop_i_name,"smokeStatus")==0) {
					prop_i_vlaue=read_smoke_status("smoke"); // 调用read_smoke_status获取传感器状态
				}
				cJSON_AddBoolToObject(json_properties,prop_i_name,(cJSON_bool)prop_i_vlaue);						
			}			
		} 
		
		// 如果负责车辆进出监控里面的某些属性
		else if (strcmp(service_id,"VehicleAccessMonitorControl")==0)	 {		
			for (int i=0;i<propsarr_size;i++) {
				char * prop_i_name=cJSON_GetArrayItem(props, i)->valuestring;
				uint8_t prop_i_vlaue=0;					
				if (strcmp(prop_i_name,"gateStatus")==0) {
					prop_i_vlaue=read_servo_status("servo"); // 调用read_servo_status获取传感器状态
				}
				cJSON_AddBoolToObject(json_properties,prop_i_name,(cJSON_bool)prop_i_vlaue);						
			}			
		} 
		
		// 如果负责环境监控里面的某些属性
		else if (strcmp(service_id,"EnvironmentMonitorControl")==0)	 {		
			for (int i=0;i<propsarr_size;i++) {
				char * prop_i_name=cJSON_GetArrayItem(props, i)->valuestring;
				double prop_i_vlaue=0;					
				if (strcmp(prop_i_name,"temperature")==0) {
					prop_i_vlaue=read_DHT11_temperature("dht11"); // 调用read_DHT11_temperature获取传感器状态
				}
				else if (strcmp(prop_i_name,"humid")==0) {
					prop_i_vlaue=read_DHT11_humid("dht11"); // 调用read_DHT11_humid获取传感器状态			
				}
				else if (strcmp(prop_i_name, "ambientLight")==0){
					prop_i_vlaue=read_light_percent("light_sensor"); // 调用read_light_percent获取传感器状态	
				}
				else {
					continue;
				}
				cJSON_AddNumberToObject(json_properties,prop_i_name,prop_i_vlaue);						
			}			
		} 
		// 如果负责报警监控里面的某些属性
		else if (strcmp(service_id,"AlarmMonitorControl")==0)	 {		
			for (int i=0;i<propsarr_size;i++) {
				char * prop_i_name=cJSON_GetArrayItem(props, i)->valuestring;
				uint8_t prop_i_vlaue=0;					
				if (strcmp(prop_i_name,"alarmActive")==0) {
					prop_i_vlaue=read_buzzer_status("buzzer"); // 调用read_buzzer_status获取传感器状态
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
static void alarm_report_start(void)
{
	alarm_report_left = 5;
	alarm_report_due = HAL_GetTick();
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

	delay_init(72);
	HAL_TIM_PWM_Start(&htim3, TIM_CHANNEL_2);
	HAL_TIM_PWM_Start(&htim8, TIM_CHANNEL_1);
	HAL_ADCEx_Calibration_Start(&hadc1);
	HAL_ADCEx_Calibration_Start(&hadc3);
	__HAL_TIM_SET_COMPARE(&htim3, TIM_CHANNEL_2, 0);
	__HAL_TIM_SET_COMPARE(&htim8, TIM_CHANNEL_1, 500);
	HAL_GPIO_WritePin(LED1_ALARM_GPIO_Port, LED1_ALARM_Pin, GPIO_PIN_SET);
	HAL_GPIO_WritePin(BEEP_ALARM_GPIO_Port, BEEP_ALARM_Pin, GPIO_PIN_RESET);
	
	const char * light_prop_names[] = {"lightStatus", "lightBrightness"};
	const char * light_command_names[] = {"LIGHT_SWITCH", "LIGHT_SWITCH_BRIGHTNESS"};
	
	const char * fire_prop_names[] = {"fireStatus"};
	const char * fire_command_names[] = {NULL};
	
	const char * smoke_prop_names[] = {"smokeStatus"};
	const char * smoke_command_names[] = {NULL};	
	
	const char * vehicle_access_prop_names[] = {"gateStatus"};
	const char * vehicle_access_command_names[] = {"GEAR_OPEN"};
	
	const char * vehicle_prop_names[] = {NULL};
	const char * vehicle_command_names[] = {NULL};
		
	const char * environment_prop_names[] = {"temperature", "humid", "ambientLight"};
	const char * environment_command_names[] = {NULL};

	const char * alarm_prop_names[] = {"alarmActive"};
	const char * alarm_command_names[] = {"ALARM_RESET"};
	
	const char * service_names[] = {
		"LightMonitorControl",
		"FireMonitorControl",
		"SmokeMonitorControl",
		"VehicleAccessMonitorControl",
		"VehicleMonitorControl",
		"EnvironmentMonitorControl",
		"AlarmMonitorControl"
	};
		
	cJSON * light_service = create_service(light_prop_names, 2, light_command_names, 2);
	cJSON * fire_service = create_service(fire_prop_names, 1, fire_command_names, 0);
	cJSON * smoke_service = create_service(smoke_prop_names, 1, smoke_command_names, 0);
	cJSON * vehicle_access_service = create_service(vehicle_access_prop_names, 1, vehicle_access_command_names, 1);
	cJSON * vehicle_service = create_service(vehicle_prop_names, 0, vehicle_command_names, 0);
	cJSON * environment_service = create_service(environment_prop_names, 3, environment_command_names, 0);
	cJSON * alarm_service = create_service(alarm_prop_names, 1, alarm_command_names, 1);
	
	cJSON * services[] = {
		light_service,
		fire_service,
		smoke_service,
		vehicle_access_service,
		vehicle_service,
		environment_service,
		alarm_service,
	};
	
	cJSON * json_my_duties = create_duties(services, service_names, 7);
	
	cJSON * light_props_arr = cJSON_GetObjectItemCaseSensitive(light_service, "props");
	cJSON * fire_props_arr = cJSON_GetObjectItemCaseSensitive(fire_service, "props");
	cJSON * smoke_props_arr = cJSON_GetObjectItemCaseSensitive(smoke_service, "props");
	cJSON * vehicle_access_props_arr = cJSON_GetObjectItemCaseSensitive(vehicle_access_service, "props");
	cJSON * environment_props_arr = cJSON_GetObjectItemCaseSensitive(environment_service, "props");
	cJSON * alarm_props_arr = cJSON_GetObjectItemCaseSensitive(alarm_service, "props");
	
	//(2) 请求与网关建立TCP连接（支持socket通信）  // 本地硬件测试：连接与发送已全部注释
	if (ATK_MW8266_detect()==0)
	  while(1);	//如果检测不到WIFI通信模组8266，结束
	if (WIFI_Connect("9201","92019201")==0)//连接书房路由器	
	  while(1);	//如果无法接入WIFI路由器，结束
	if (tcpserver_connect("192.168.1.39","8086")==0) // 这里连接树莓派网关 192.168.1.39:8086
	  while(1); //如果无法与网关建立TCP连接，结束
	
	//(3)设备上线初始，向网关注册自己职责			
	/*
	 终端设备上线，向网关汇报自己的职责发送一条"dev_duties"消息：
	 {  
	 'msg_type':"dev_duties",  
		服务名1:{ "props":[属性名1,属性名2...], "commands":[命令名1,命令名2...] } ,  
		服务名2:{ "props":[属性名1,属性名2...], "commands":[命令名1,命令名2...] } ,。。。	   
	 }
	 */	
	char* str_json_my_duties=cJSON_Print(json_my_duties);
	printf("本STM32单片机的职责:%s\n",str_json_my_duties);
	STM32_Device_Send(str_json_my_duties);
	cJSON_free(str_json_my_duties);// 释放cJSON_Print生成的字符串占用的堆内存
	
  /* USER CODE END 2 */

  /* Infinite loop */
  /* USER CODE BEGIN WHILE */
  while (1)
  {
	/* (1) 火焰、烟雾触发报警 */
	if (exti_flame_event || exti_smoke_event) {
		exti_flame_event = 0;
		exti_smoke_event = 0;
		alarm_start();
		alarm_report_start();
	}
	/* KEY2 模拟火警：锁存，直到 KEY1 消警 */
	if (exti_key2_event) {
		exti_key2_event = 0;
		key2_alarm_latched = 1;
		alarm_start();
		alarm_report_start();
	}
	/* (2) KEY1 手动消警 */
	if (exti_key1_event) {
		exti_key1_event = 0;
		key2_alarm_latched = 0;
		alarm_stop();
		immediate_report_mask |= (1u << 1) | (1u << 2) | (1u << 6);
	}
	/* (2.1) 没有烟雾、没有火焰且不是 KEY2 模拟火警时，自动消警 */
	if (alarm_is_active() &&
	    read_flame_status("flame") == 0 &&
	    read_smoke_status("smoke") == 0 &&
	    key2_alarm_latched == 0) {
		alarm_stop();
		immediate_report_mask |= (1u << 1) | (1u << 2) | (1u << 6);
	}
	/* (3) KEY0 或云端 GEAR_OPEN 抬杆，保持 2 秒后自动落杆；非阻塞，抬杆期间忽略重复触发 */
	if (exti_key0_event || gear_open_event) {
		uint32_t now_tick = HAL_GetTick();
		exti_key0_event = 0;
		gear_open_event = 0;
		if (!gear_is_open &&
		    (gear_last_change_tick == 0u ||
		     (uint32_t)(now_tick - gear_last_change_tick) >= GEAR_REOPEN_COOLDOWN_MS)) {
			gear_is_open = 1;
			gear_last_change_tick = now_tick;
			switch_servo_status("servo", 1);
			gear_close_due_tick = now_tick + GEAR_OPEN_HOLD_MS;
			immediate_report_mask |= (1u << 3);
		}
	}
	if (gear_is_open && (int32_t)(HAL_GetTick() - gear_close_due_tick) >= 0) {
		gear_is_open = 0;
		gear_last_change_tick = HAL_GetTick();
		switch_servo_status("servo", 0);
		immediate_report_mask |= (1u << 3);
	}

	/* (3.1) 状态变化立即上报：只发送被标记的服务，不等待 2 秒周期 */
	if (immediate_report_mask != 0u) {
		uint32_t report_mask = immediate_report_mask;
		immediate_report_mask = 0u;
		for (int i = 0; i < 7; i++) {
			cJSON * props;
			if ((report_mask & (1u << i)) == 0u)
				continue;
			props = cJSON_GetObjectItemCaseSensitive(services[i], "props");
			if (props != NULL && cJSON_GetArraySize(props) > 0) {
				stm32_property_post_to_gateway(service_names[i], props);
			}
		}
	}

	/* (4) 报警灯 LED1 闪烁 */
	alarm_led_update();

	/* (4.1) 报警上报：立即开始，每隔 10 秒一次，连续 5 次，Fire/Smoke/Alarm */
	if (alarm_report_left > 0u) {
		uint32_t now;
		int k;
		int idx;
		cJSON * props;
		now = HAL_GetTick();
		if ((int32_t)(now - alarm_report_due) >= 0) {
			alarm_report_due = now + 10000u;
			alarm_report_left--;
			for (k = 0; k < 3; k++) {
				idx = alarm_report_idx[k];
				props = cJSON_GetObjectItemCaseSensitive(services[idx], "props");
				if (props != NULL && cJSON_GetArraySize(props) > 0) {
					stm32_property_post_to_gateway(service_names[idx], props);
				}
			}
		}
	}

	/* (5) 每 2 秒向网关上报一次本机负责的全部服务属性 */
	if ((uint32_t)(HAL_GetTick() - last_report_tick) >= 10000u) {
		last_report_tick = HAL_GetTick();
		for (int i = 0; i < 7; i++) {
			cJSON * props = cJSON_GetObjectItemCaseSensitive(services[i], "props");
			if (props == NULL || cJSON_GetArraySize(props) == 0)
				continue;
			stm32_property_post_to_gateway(service_names[i], props);
		}
	}

	HAL_Delay(10);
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


void HAL_GPIO_EXTI_Callback(uint16_t GPIO_Pin)
{
	switch (GPIO_Pin) {
	case GPIO_PIN_0:
		exti_flame_event = 1;   /* PC0 火焰传感器 */
		break;
	case GPIO_PIN_1:
		exti_smoke_event = 1;   /* PC1 烟雾传感器 */
		break;
	case GPIO_PIN_4:
		exti_key0_event = 1;    /* PE4 KEY0 本地抬杆 */
		break;
	case GPIO_PIN_3:
		exti_key1_event = 1;    /* PE3 KEY1 消警 */
		break;
	case GPIO_PIN_2:
		exti_key2_event = 1;    /* PE2 KEY2 报警 */
		break;
	default:
		break;
	}
}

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
