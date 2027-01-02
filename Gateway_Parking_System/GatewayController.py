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

from GatewayCommandListener import *
from GatewayPropertyListener import *
from globaltable  import * #系统三种总表

logging.basicConfig(level=logging.INFO,format="%(asctime)s - %(threadName)s - \
                     %(filename)s[%(funcName)s] - %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

# 2. 自定义一个网关控制器类，用于在网关上创建一个网关设备对象，实现连接华为云物联网平台

class GatewayController:
    # 定义一个类属性，用以控制运行日志输出
    #_logger = logging.getLogger(__name__)
    
   #(2.1)定义构造方法__init__，创建实例属性，用以保存连接华为云平台"1#网关控制器"连接参数
    def __init__(self, server_uri, port, device_id, secret, iot_cert_file_path):
        self.server_uri = server_uri
        self.port = port
        self.hwiot_device_id = device_id
        self.secret = secret
        self.iot_cert_file_path = iot_cert_file_path
    
    #(2.2)定义实例方法
    def connect_huawei_aiot(self):

        #(2.2.1) 创建连接设备device（一个IotDevice类对象）用作构造振听器对象的实参  
        connect_auth_info = ConnectAuthInfo()
        connect_auth_info.server_uri = self.server_uri
        connect_auth_info.port = self.port
        connect_auth_info.id = self.hwiot_device_id
        connect_auth_info.secret = self.secret
        connect_auth_info.iot_cert_path = self.iot_cert_file_path 
        client_conf = ClientConf(connect_auth_info)
        hwiot_device = IotDevice(client_conf) #创建华为物联网设备对象
    
        #(2.2.2) 设备连接华为云物联网平台
        if hwiot_device.connect()!= 0: #设备发起连接
            self._logger.info("connect to huawei iot fail!! " )
            return
        
        self.mqtt_client=hwiot_device.get_client() 
        # 获得MQTT客户端对象

        #(2.2.3)  分别创建网关设备"属性"侦听器对象p_listener和"命令"侦听器对象
        self.property_listener=GatewayPropertyListener(self.mqtt_client) 
        self.command_listener=GatewayCommandListener(self.mqtt_client)

        #(2.2.4)  设置设备侧MQTT客户端对象mqtt_client的两个侦听器
        self.mqtt_client.set_properties_listener(self.property_listener)
        self.mqtt_client.set_command_listener(self.command_listener)

    #2.3 自定义静态方法send_msg_to_term
    '''
    功能：用于网关向设备(终端STM32、边缘设备JETSON)发送消息(查询/设置属性操作、下达命令操作)
    参数1：skt_tcpserver_x：负责TCP通信数据发送/接收的套接字对象
    参数2：tup_client_x：二元组（IP,PORT），分别是客户端(STM32、JETSON)的IP地址和端口号
    '''
    @staticmethod
    def send_msg_to_term(skt_server_x, tup_client_x):
       
        terminal_ip=tup_client_x[0]  
        ''' 
        （2.3.1）等待本线程服务的终端的专用南向管道创建创建成功
        '''  
        que_南向=queue.Queue(512)
        while not que_南向.empty():#线程初始化，清空一次队列 
            que_南向.get() 

        '''
            因多线成调度，无法确定面向同一个终端设备的一对WIFI通信线程
         send_msg_to_term与receive_msg_from_term调度先后。
         这一对线程总共需要为这个终端设备创建5个队列（南向1个，北向4个）。
         可能receive_msg_from_term先被调度，已经在dict_在线终端管道总表中加入
         terminal_ip键值对（北线队列），故以下代码不能直接对线终端管道总表的
         terminal_ip赋值。
        '''
        if  terminal_ip in  dict_在线终端管道总表.keys():#追加d
            dict_在线终端管道总表[terminal_ip]= \
                 {**(dict_在线终端管道总表[terminal_ip]), 'south':que_南向}
        else:#新增
            dict_在线终端管道总表[terminal_ip]={'south':que_南向}

        ''' 
        （2.3.2）线程主循环，循环接收设备消息，并分类处理, 从南向队列中读取MQTT下发
            的消息，通过WIFI发送给本线程面向的终端设备
        '''   
        
        while True:  
                    
            str_msg_gtw_to_dev= dict_在线终端管道总表[terminal_ip]['south'].get()
            #查收一次南向队列，如果队列非空，则读取一条用户操作的消息，否则则线程阻塞

            logger.info("网关从终端设备{}专用的的南向管道中读出消息{}，并通过WIFI下发给该设备".\
                              format( tup_client_x,str_msg_gtw_to_dev)) 
            try:                
               skt_server_x.send(str_msg_gtw_to_dev.encode(encoding='utf-8'))             
               # 转发此消息给终端设备（STM32单片机/JETSON），如果发送缓冲区非空，阻塞
            except:
               break  #退出循环，函数返回，线程终止       
                      

    #2.4 自定义静态方法receive_msg_from_term（线程函数）
    '''
    功能：用于网关接收设备(终端STM32、边缘设备JETSON)上报的消息(属性数据)
    参数1：skt_tcpserver_x：负责TCP通信数据发送/接收的套接字对象
    参数2：tup_client_x：二元组（IP,PORT），分别是客户端(STM32、JETSON)的IP地址和端口号
    '''

    @staticmethod
    def receive_msg_from_term(skt_server_x, tup_client_x):
        #(2.4.1)创建本终端的4个北向队列(管道)，以字典的形式组织
        '''
        为本线程服务的终端创建4个北向队列，用于网关中receive_msg_from_term线程
        向MQTT线程或者property_post_relay线程传送不同类别的消息。并添加到
        "在线终端管道总表"
        dict_在线终端管道总表=
        { 在线终端a的ip:{  'north_command_rsp':北向命令应答队列a, 
                        'north_propset_rsp':北向属性设置应答队列a,
                        'north_propget_rsp':北向属性查询应答队列a,
                        'north_prop_post':北向属性提交队列a
                        'south':南向队列a }，
         在线终端b的ip:{  'north_command_rsp':北向命令应答队列b, 
                        'north_propset_rsp':北向属性设置应答队列b,
                        'north_propget_rsp':北向属性查询应答队列b,
                        'north_prop_post':北向属性提交队列b
                        'south':南向队列b }，
          ........
       }

        '''

        terminal_ip=tup_client_x[0]  
        que_北向命令应答=queue.Queue(512)
        que_北向属性设置应答=queue.Queue(512)
        que_北向属性查询应答=queue.Queue(512)
        que_北向属性提交=queue.Queue(512)
        
       
        while not que_北向命令应答.empty():#线程初始化，清空一次队列 
            que_北向命令应答.get()
        while not que_北向属性设置应答.empty():#线程初始化，清空一次队列 
            que_北向属性设置应答.get()
        while not que_北向属性查询应答.empty():#线程初始化，清空一次队列 
            que_北向属性查询应答.get()
        while not que_北向属性提交.empty():#线程初始化，清空一次队列 
            que_北向属性提交.get()
        
        '''
            因多线成调度，无法确定面向同一个终端设备的一对WIFI通信线程
         send_msg_to_term与receive_msg_from_term调度先后。
         这一对线程总共需要为这个终端设备创建5个队列（南向1个，北向4个）。
         可能send_msg_to_term先被调度，已经在dict_在线终端管道总表中加入
         terminal_ip键值对（南向队列），故以下代码不能直接对线终端管道总表的
         terminal_ip赋值。
        '''
       
        if  terminal_ip in  dict_在线终端管道总表.keys():#追加
            dict_在线终端管道总表[terminal_ip]=  \
                    {**(dict_在线终端管道总表[terminal_ip]), \
                     'north_command_rsp':que_北向命令应答,\
                     'north_propset_rsp':que_北向属性设置应答,\
                     'north_propget_rsp':que_北向属性查询应答 ,\
                     'north_prop_post':que_北向属性提交 
                     } 
        else:#新增
            dict_在线终端管道总表[terminal_ip]=  \
                    {
                     'north_command_rsp':que_北向命令应答,\
                     'north_propset_rsp':que_北向属性设置应答,\
                     'north_propget_rsp':que_北向属性查询应答 ,\
                     'north_prop_post':que_北向属性提交
                     } 
                                                           
       
                                                            
        #(2.4.2)线程主循环，循环接收设备消息，并分类处理
                    
        while True:   
            str_msg_dev_to_gtw=" "
            try:                                        
                  str_msg_dev_to_gtw = skt_server_x.recv(4096).decode(encoding = "utf-8")
                  if str_msg_dev_to_gtw[0]!='{' or str_msg_dev_to_gtw[-1]!='}':   
                      continue
            except: #如果当前终端下线异常，调用skt_server_x会出现异常
               break#退出循环，函数返回，线程终止 
        	
            '''
            查收一次套结字接受缓冲区(4096字节)，如有终端设备（STM32/ETSON）
            上报的消息则线程继续，否则线程阻塞
           '''
            logger.info("网关通过WIFI收到来自设备{}的消息:{}".format(tup_client_x,str_msg_dev_to_gtw))        
            decoder = json.JSONDecoder()
            decode_pos = 0
            received_text = str_msg_dev_to_gtw
            while decode_pos < len(received_text):
                while decode_pos < len(received_text) and received_text[decode_pos].isspace():
                    decode_pos += 1
                if decode_pos >= len(received_text):
                    break
                try:
                    dict_msg_dev_to_gtw, decode_end = decoder.raw_decode(received_text, decode_pos)
                except json.JSONDecodeError as exc:
                    logger.error("网关解析终端{}的JSON失败: {}；原始内容: {}".format(
                        terminal_ip, exc, received_text))
                    break
                decode_pos = decode_end
                if not isinstance(dict_msg_dev_to_gtw, dict):
                    continue
                msg_type = dict_msg_dev_to_gtw.get('msg_type', "")
                one_message_text = json.dumps(dict_msg_dev_to_gtw, ensure_ascii=False)
              
                ''' 
                *** 如果设备上报的消息是初上线时候上报的本终端职责消息(不加入北向队列)，
                    则需要将自己职责汇入到系统总的职责字典dict_在线终端职责总表中：

               ***  终端上报的自身职责表结构：
               dict_自身职责表=
               {  
                 'msg_type':"dev_duties",  
                 服务名1:{ "props":[属性名1,属性名2...], "commands":[命令名1,命令名2...] } ,  
                 服务名2:{ "props":[属性名1,属性名2...], "commands":[命令名1,命令名2...] } ,
                 ......    
               }

               ***以下程序段，根据每次新上线设备上报的自身职责表，创建/更新在线终端职责总表：
               dict_在线终端职责总表=
                {  
                  服务名1:{ "props":{属性名1：终端ip1，属性名2：终端ip2，...},
                                 "commands":{命令名1:终端ip1,命令名2:终端ip2,...,} },
                  服务名2:{ "props":{属性名1：终端ip1，属性名2：终端ip2，...},
                                 "commands":{命令名1:终端ip1,命令名2:终端ip2,...,} }
                   ..................  
                 }        
                 ''' 
                if   msg_type== 'dev_duties':
                    dict_msg_dev_to_gtw.pop('msg_type')
                    dict_自身职责表=dict_msg_dev_to_gtw
                    for service_i   in   dict_自身职责表.keys():
                        if service_i not in dict_在线终端职责总表.keys():
                            dict_在线终端职责总表[service_i] ={}
                            dict_在线终端职责总表[service_i]["props"] ={}
                            dict_在线终端职责总表[service_i]["commands"] ={}
                        
                        for prop_i  in  dict_自身职责表[service_i]["props"]: 
                            dict_在线终端职责总表[service_i]["props"][prop_i ]=terminal_ip
                        for command_i  in  dict_自身职责表[service_i]["commands"]:
                            dict_在线终端职责总表[service_i]["commands"][command_i ]=terminal_ip
                    logger.info("dict_在线终端职责总表={}".format(str(dict_在线终端职责总表)))
                    with open("在线终端职责总表.json", "w", encoding="utf-8") as f:
                          json.dump(dict_在线终端职责总表, f, ensure_ascii=False, indent=2)

                #以下根据消息类型，分发不同的北向队列
                elif  msg_type== 'prop_set_rsp':
                    logger.info("将设备{}上报的属性设置应答消息{}加入该设备的北向管道north_propset_rsp ".\
                                format(terminal_ip,dict_msg_dev_to_gtw))
                    dict_在线终端管道总表[terminal_ip]['north_propset_rsp'].put(one_message_text)
                
                elif  msg_type== 'prop_get_rsp':
                    logger.info("将设备{}上报的属性查询应答消息{}加入该设备的北向管道north_propget_rsp ".\
                                format(terminal_ip,dict_msg_dev_to_gtw))
                    dict_在线终端管道总表[terminal_ip]['north_propget_rsp'].put(one_message_text)

                elif  msg_type== 'command_rsp':
                    logger.info("将设备{}上报的命令应答消息{}加入该设备的北向管道north_command_rsp ".\
                                format(terminal_ip,dict_msg_dev_to_gtw))
                    dict_在线终端管道总表[terminal_ip]['north_command_rsp'].put(one_message_text)

                else :
                    logger.info("将设备{}上报的属性提交消息{}加入该设备的北向管道north_prop_post ".\
                                format(terminal_ip,dict_msg_dev_to_gtw))
                    dict_在线终端管道总表[terminal_ip]['north_prop_post'].put(one_message_text)
