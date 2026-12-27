'''
作者：张后旗
版本：2.2
时间：2025-12-2

本程序由浙江财经大学信息技术与人工智能学院张后旗开发，供作者“智能物联网实践”课程、
指导学生竞赛、指导毕业设计使用，未经授权，他人不得使用！

注释：

终端设备：指STM32/JETSON NANO等
terminal_ip: 指终端设备的IP地址
hwiot_device: 扮演华为物联网平台上设备，用于登录、认证
mqtt_client: 扮演扮演华为物联网平台上MQTT的一个客户端，职能是负责与华为云端MQTT服务端通信
gtw_1: 网关(如树莓派等)，职能是：物联网设备、MQTT客户端、本地传感网TCP服务端

'''

# 1. 初始准备：导入SDK，设置运行日志输出格式

from __future__ import absolute_import
from typing import List
import time
import logging
import random
import ctypes
import socket #导入套结字处理模块
from threading import Thread #导入线程类
import queue #导入队列处理模块
import json #导入json格式字符串模块处理模块
import sys
import inspect
import traceback

from iot_device_sdk_python.client.client_conf import ClientConf
from iot_device_sdk_python.client.connect_auth_info import ConnectAuthInfo
from iot_device_sdk_python.iot_device import IotDevice
from iot_device_sdk_python.client.listener.property_listener import PropertyListener
from iot_device_sdk_python.client.request.service_property import ServiceProperty
from iot_device_sdk_python.client import iot_result
from iot_device_sdk_python.client.listener.command_listener  import CommandListener
from iot_device_sdk_python.client.request.command_response import CommandRsp

from globaltable  import * #系统三种总表

logging.basicConfig(level=logging.INFO,format="%(asctime)s - %(threadName)s - \
                     %(filename)s[%(funcName)s] - %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)


# 2. 自定义一个云端命令侦听类
'''
    用于在网关上创建侦听云端下发的命令消息，向终端设备转发，
并将终端设备的应答向云端转发
'''

class GatewayCommandListener(CommandListener):

    #(2.1) 构造方法，构建一个实例属性mqtt_client（SDK中定义的DeviceClient类），由参数mqtt_client_x传入
    def __init__(self, mqtt_client_x):       
        self.mqtt_client =mqtt_client_x
        self.lst_dict_command_rsp=[]#用于存放从设备north_command_rsp管道中读出来的设备应答字典

    #(2.2) 实例方法on_command
    """
        网关上运行的MQTT客户端线程侦听到云端"下发命令"消息,即
        topic = $oc/devices/your device_id/sys/commands/request_id=your request_id
        时，回调此函数  。
        参数：
         request_id:      请求id
         service_id:      服务id
        command_name:    命令名
         paras:           命令参数
    """
    def on_command(self, request_id: str, service_id: str, command_name: str, paras: dict):

        # (2.2.1)用户根据具体情况，进行处理(业务逻辑)
        #(2.2.1.1)提示网关收到云端下达命令的消息 （用户一次只能下达一个命令）
        logger.info("\n网关收到云端下发的命令！") 

        
        #(2.2.1.2)将命令及参数转换成json消息
        dict_command={"msg_type":"command", \
                                     "request_id":request_id, "service_id":service_id,\
                                    "command_name":command_name, "paras":paras }
        str_json_command=json.dumps(dict_command)

        
        #(2.2.1.3)查看dict_在线终端职责总表,找出负责当前这个服务命令的终端设备(stm32/jetson)
        try: 
               
            terminal_ip=dict_在线终端职责总表[service_id]["commands"][command_name]
            #可能产生KeyError异常（负责此命令的终端设备未上线，在线终端职责总表中无此命令相关记录）
        except KeyError:    
            result ="FAIL!"
            logger.info( "职责总表中查不到对当前命令负责的设备，需要相关设备重新上线注册自身职责！")
            logger.info("提前向云端作命令应答，结束本次命令处理！\n") 
            command_rsp = CommandRsp()
            command_rsp.result_code = CommandRsp.success_code()
            command_rsp.response_name = command_name
            command_rsp.paras = {"content": result}
            self.mqtt_client.respond_command(request_id, command_rsp)
            return 
            
        try:

            #(2.2.1.4)将命令消息加入往负责该命令的设备的南向队列
            logger.info("网关下发到终端{}的南向管道命令消息:\n{}\n".format(terminal_ip , str_json_command ) )        
            dict_在线终端管道总表[terminal_ip]['south'].put(str_json_command)
           
            #(2.2.1.5)查收终端设备对该命令的执行后的应答
            """
                  此处要考虑到多线程，对同一个设备的多个命令共用一个north_command_rsp管道，即一个管道中可能有
             多个命令应答。为此，下发命令给设备后，立即先判断北向命令应答管道，如果非空（有其他命令的应答），
             先读空管道并保存到应答列表中(以供其它等此应答的线程使用)，读空之后，再以阻塞方式（最多阻塞10s）后读管道
             一次并保存到应答列表中。 遍历应答列表，检查有没有本此命令(request_id)的应答。根据有无应答，给出结果。
            """
            
            while (not dict_在线终端管道总表[terminal_ip]['north_command_rsp'].empty()):
                 str_json_command_rsp=dict_在线终端管道总表[terminal_ip]['north_command_rsp'].get()
                 dict_command_rsp=json.loads(str_json_command_rsp)                 
                 self.lst_dict_command_rsp.append(dict_command_rsp)
            else:                 
                 str_json_command_rsp=dict_在线终端管道总表[terminal_ip]['north_command_rsp'].get(timeout=10)          
                 dict_command_rsp=json.loads(str_json_command_rsp)
                 self.lst_dict_command_rsp.append(dict_command_rsp)
            
            lst_dict_command_rsp=self.lst_dict_command_rsp.copy()
            for dict_command_rsp_i in lst_dict_command_rsp:		
                 if  (dict_command_rsp_i['request_id']==request_id ):
                      result="SUCCESS!"                     
                      logger.info("网关读到终端{}的北向管道north_command_rsp的本次下发命令应答：\n{}\n".\
                                            format( terminal_ip,str(dict_command_rsp_i ) ) )
                      self.lst_dict_command_rsp.remove(dict_command_rsp_i)
                      break
            else:
                 result ="FAIL!"
                 logger.info("网关未能从终端设备{}的北向管道中读到对本次命令请求的应答 !\n ".format(terminal_ip))
        except  queue.Empty:
            result="FAIL!"
            logger.info("网关读终端{}的北向管道，超时未收到应答 ! \n".format(terminal_ip))
        except KeyError:    
            result ="FAIL!"
            logger.info("终端{}的南向或北向管道操作出错，稍等后重试 !\n ".format(terminal_ip))
                        
        # (2.2.2)响应云平台， 命令执行情况
        logger.info("网关向云端应答，反馈本次命令执行的结果！") 
        command_rsp = CommandRsp()
        command_rsp.result_code = CommandRsp.success_code()
        command_rsp.response_name = command_name
        command_rsp.paras = {"content": result}
        self.mqtt_client.respond_command(request_id, command_rsp)