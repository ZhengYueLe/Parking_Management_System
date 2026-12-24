/*
 *	******************************************************************************
 *	本程序只供浙江财经大学张后旗老师主讲课程、竞赛指导、及项目开发学习使用，
 *  未经作者本人许可，不得用于其它任何用途
 *	适用于：STM32F103开发板
 *	作者：张后旗
 *	创建日期:2026-10-19
 *	版本：V2.4
 *	版权所有，盗版必究。
 * *	******************************************************************************/

#ifndef _ATK_MW8266_H_

		#define _ATK_MW8266_H_
		#include "usart.h"
		#define RX_BUFF_SIZE 256   /* 单次最大接收字节数 */
		#define MAX_RETRY  5
		   
/*zhq26-8-4
函数名：set_8266_at_mode
功能：将通信模组ATK8266设置为AT模式(可以执行AT命令)
参数：无	
返回值：无
	透传模式:这是一个专为高效传输大量数据而设的模式。一旦进入，8266模块就像
		 一根“数据管道”，STM32通过串口发给它的所有内容，都会被它原封不动地通过网络
		 发送出去，而不会再当作AT指令来解析。
	AT命令模式:这是模块的默认状态。在此模式下，STM32发送的所有AT指令都会被
		 8266模块解析并执行。					 	
*/	
void set_8266_at_mode(void);	
	
	
/*zhq26-7-23
函数名：cmd_send_check
功能：向通信模组ATK8266发送AT指令，并检查指令执行结果
参数：
	cmd:AT 命令字符串
  
	timeout_ms ：等待通信模组一帧应答的最长时间，以ms为单位
返回值：
    1：成功
    0：失败
*/  	
uint8_t cmd_send_check(char cmd[],uint32_t timeout_ms);


/*zhq26-7-23
函数名：ATK_MW8266_detect
功能：测试WIFI通信模组ATK8266的AT启动
返回值：
    1：成功
    0：失败
*/
uint8_t ATK_MW8266_detect(void );

/*zhq26-7-23
函数名：WIFI_Connect
功能：接入WIFI网络
参数：
	wifi_ssid：路由器SSID
  wifi_pwd：路由器密码

返回值：
    1：成功
    0：失败
*/
uint8_t WIFI_Connect(char *wifi_ssid,char *wifi_pwd );


		uint8_t tcpserver_connect(char *tcpserver_ip,char *tcpserver_port);
		uint8_t STM32_Device_Send(char *json_message);
		
		void STM32_net_disconnect(void);
		
		
/*zhq26-7-23
函数名：tcpserver_connect
功能：WIFI网络接入
参数：
		tcpserver_ip：TCP服务器的IP地址
		tcpserver_port：TCP服务器的端口号
返回值：
    1：成功
    0：失败
*/
uint8_t tcpserver_connect(char *tcpserver_ip,char *tcpserver_port);


/*zhq26-7-23
函数名：STM32_Device_Send
功能：STM32终端设备向通信模组发送一次数据
参数：
		message:待发送的字符串    
返回值：
    1：成功
    0：失败
*/
uint8_t STM32_Device_Send(char *message);

/*zhq26-7-23
函数名：STM32_net_disconnect
功能：STM32终端设备断开TCP连接、断开WIFI
参数：
		无
返回值：
    无
*/
void STM32_net_disconnect(void);
		
#endif
