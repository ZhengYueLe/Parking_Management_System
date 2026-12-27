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

logging.basicConfig(level=logging.INFO,format="%(asctime)s - %(threadName)s - \
                     %(filename)s[%(funcName)s] - %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

from globaltable  import * #系统三种总表

# 2. 自定义一个属性操作侦听类
"""
    用于在网关上创建侦听云端下发的属性操作(设置/查询)消息，向终端设备转发，
并将终端设备的应答向云端转发。
"""

class GatewayPropertyListener(PropertyListener):

    #(2.1) 构造方法，构建一个实例属性mqtt_client（SDK中定义的DeviceClient类），由参数mqtt_client_x传入
    def __init__(self, mqtt_client_x):       
        self.mqtt_client =mqtt_client_x
        self.lst_dict_propset_rsp=[] #用于存放从设备north_propset_rsp管道中读出来的设备应答字典
        self.lst_dict_propget_rsp=[] #用于存放从设备north_propget_rsp管道中读出来的设备应答字典

    #(2.2) 实例方法on_property_set
    """
        网关上运行的MQTT客户端线程侦听到云端"设置属性"消息,即
        topic= $oc/devices/your device_id/sys/properties/set/response/request_id=*
        时，回调此函数  。
        参数：
        request_id:  : str
         lst_service_property:    List<ServiceProperty>
    """

    def on_property_set(self, request_id: str, lst_service_property: List[ServiceProperty]):
        # (2.2.1)显示云端下发的属性设置消息中各项相关信息:            
        logger.info("\n网关收到云端下发的用户属性设置操作！") 
       
        """ 
        列表lst_service_property是由1个或多个ServiceProperty类对象封装而成的。
              ServiceProperty类对象（如service_property_i）有两个实例属性 ：
              service_property_i.service_id, 服务的名称（str）,如"LightMonitorControl"
              service_property_i.properties 属性设置字典(dict), 如{"light1Status":True, light2Status:False}
        """

        # (2.2.2)处理云端下发的属性设置消息: 
        """
            以服务为单位，对于本次用户属性设置操作中涉及到的每项服务，进行如下操作：
            a)查阅在线终端职责总表，创建一个的涉及本服务的所有属性设置的责任归属表！
            b)向各个责任终端的南向管道下达相关任务。
            c)查收各个终端北向属性设置管道，获取各个终端设备的应答
            d)根据收到各个终端的应答，向云端应答属性设置结果 
        """

        logger.info("\n开始以服务为单位，对于本次用户属性设置操作中涉及到的每项服务，进行处理！")
        result=[]   #result列表用以记录每个服务涉及到的客户端属性设置的结果，0成功，1失败，2超时
        for service_property in lst_service_property: 
           #(2.2.2.1) 创建"属性设置责任归属表"，记录当前任务的各分项任务的负责者
           """
            查阅"dict_在线终端职责总表"，创建当前服务中需设置的属性的责任归属表！            
            在线终端职责总表结构：
            dict_在线终端职责总表=
             {  服务名1:{ "props":{属性名1：终端ip1，属性名2：终端ip2，...},
                         "commands":{命令名1:终端ip1,命令名2:终端ip2,...,} },
                服务名2:{ "props":{属性名1：终端ip1，属性名2：终端ip2，...},
                         "commands":{命令名1:终端ip1,命令名2:终端ip2,...,} }
             }

            当前服务中需设置的属性的责任归属表结构： 
            dict_属性设置责任归属表=
              { 
	 客户端1 IP: {属性1名:属性1值,属性2名:属性2值,...  }
	 客户端2 IP: {属性1名:属性1值,属性2名:属性2值,...  }
              }
           """
           service_id=service_property.service_id  
           dict_属性设置责任归属表={}
           try:
                for property_name in service_property.properties: 
                    terminal_ip=dict_在线终端职责总表[service_id]["props"][property_name]
                 #可能发生KeyError异常（负责此属性的设备未上线）
                    property_val=service_property.properties[property_name] 
                    if  terminal_ip not in dict_属性设置责任归属表:
                        dict_属性设置责任归属表[terminal_ip]={property_name:property_val}
                    else:
                        dict_属性设置责任归属表[terminal_ip] ={ **dict_属性设置责任归属表[terminal_ip],\
                                                                property_name:property_val  } 
                logger.info("dict_属性设置责任归属表=\n{}\n".format(str(dict_属性设置责任归属表)))       
           except KeyError :
                result.append(1)
                logger.info( "职责总表中找不到对当前服务的属性设置负责的终端，\
                              需要相关设备重新上线注册自身职责！提前结束本服务属性设置\n")                        
                continue #提前进入下一轮循环，处理下一项服务中的属性设置
            
           #(2.2.2.2) 向对当前属性设置各分项任务负有责任的终端南向管道加入属性设置消息      
           for terminal_ip in dict_属性设置责任归属表:
                dict_prop_set={'msg_type':"prop_set", 'request_id':request_id,\
                                     'service_id':service_id,  "properties":dict_属性设置责任归属表[terminal_ip] }
                str_json_prop_set=json.dumps(dict_prop_set)
                dict_在线终端管道总表[terminal_ip]['south'].put( str_json_prop_set)
                logger.info("网关下发到终端{}的南向管道属性设置消息：\n{}\n".format(terminal_ip,str_json_prop_set))


                
           #(2.2.2.3) 查收各个终端北向管道的属性设置应答
      
           for terminal_ip in dict_属性设置责任归属表:
                try: 
                          
                     str_json_propset_rsp=dict_在线终端管道总表[terminal_ip]['north_propset_rsp'].get(timeout=10)                         
                     dict_propset_rsp=json.loads(str_json_propset_rsp)
                     self.lst_dict_propset_rsp.append(dict_propset_rsp)
	
                     if  (dict_propset_rsp['request_id']==request_id ):
                               result.append(0)
                               logger.info("网关从终端设备{}的北向管道north_propset_rsp中读到对本次属性设置应答:{}\n\n". \
                                                                                  format( terminal_ip, str(dict_propset_rsp ) ))                              
                except  queue.Empty:
                     result.append(2)
                     logger.info("网关读终端{}的北向管道north_propset_rsp超时\n ! ! ".format(terminal_ip)) 
                             
        # (2.2.3) 向云端转达属性设置结果
        
        if   1  in result  :
                self.mqtt_client.respond_properties_set(request_id, iot_result.FAIL )
        elif 2 in result:
                self.mqtt_client.respond_properties_set(request_id, iot_result.TIMEOUT )
        elif  0 in result  :
                self.mqtt_client.respond_properties_set(request_id, iot_result.SUCCESS )
   
                
    #(2.3) 实例方法on_property_get
    """
        网关上运行的MQTT客户端线程侦听到云端"查询属性"消息,即
        topic= $oc/devices/your device_id/sys/properties/get/response/
        request_id=your request_id时，回调此函数  。
        处理读属性。多数场景下，用户可以直接从平台读设备影子.
        此接口用于实时读取设备实时的属性值(非平台上的设备影子)。
        参数：
         request_id: : str  请求id
         service_id: str  服务id
    """
 
    def on_property_get(self, request_id: str, service_id: str):
        
        # (2.3.1) 显示云端下发的属性查询消息中的各相关信息
        logger.info("\n网关收到云端下发的用户属性查询操作！\n") 
        
        # (2.3.2) 处理云端下发的属性查询消息（规定，一次只能完整地查询一项服务的全部属性）
 
        # (2.3.2.1) 创建一个ServiceProperty类的对象，存放查询结果，并初始化空字典
        """
        service_property是 ServiceProperty类的对象：
        实例属性service_id的值是一个字符串（服务名），例如：
            service_property.service_id="LightMonitorControl"
        实例属性properties值是一个字典，，例如：
            service_property.properties={"light1Status":True,"light2Status":False,}
        }
        """
        service_property = ServiceProperty()
        service_property.service_id =service_id
        service_property.properties={}

        # (2.3.2.2)创建"属性查询责任归属表"，记录当前任务的各分项任务的负责者
        """
        查阅"dict_在线终端职责总表"，创建当前服务中需查询的属性的责任归属表！
        dict_在线终端职责总表结构：
         dict_在线终端职责总表=
             {  
	服务名1:{ "props":{属性名1：终端ip1，属性名2：终端ip2，...},
                              "commands":{命令名1:终端ip1,命令名2:终端ip2,...,} },
                	服务名2:{ "props":{属性名1：终端ip1，属性名2：终端ip2，...},
                             "commands":{命令名1:终端ip1,命令名2:终端ip2,...,} } 
             }
             
        当前服务中需查询的属性的责任归属表结构:
        dict_属性查询责任归属表=
            { 
	客户端1 IP: [属性1名,属性2名,...  ]
	客户端2 IP: [属性1名,属性2名,...  ]
             }
        """

        dict_属性查询责任归属表={}        
        try:
            """
                此处将在线终端职责总表[service_id]["props"].keys()复制成一个列表，目的是防止
                本线程线程正在迭代"dict_在线终端职责总表"字典期间，另一个终端上线注册自身职责，会修改该字典，
                就会会抛出错误:"RuntimeError:dictionat changed during iteration"
            """
            for property_name in list(dict_在线终端职责总表[service_id]["props"].keys()):    
                terminal_ip=dict_在线终端职责总表[service_id]["props"][property_name]
                if terminal_ip not in dict_属性查询责任归属表.keys():
                   dict_属性查询责任归属表[terminal_ip]=[property_name]
                else:
                   dict_属性查询责任归属表[terminal_ip].append(property_name)
            logger.info("dict_属性查询责任归属表=\n{}\n".format(str(dict_属性查询责任归属表)))
        except KeyError:#可能发生KeyError异常（负责此服务属性设置的设备未上线）
            logger.info( "在线终端职责总表找不到当前服务和属性，\
                                需要对其负责的设备重新上线注册自身职责！\n")
            logger.info("提前结束本次查询，并向云端应答!\n")
            lst_service_property = [service_property]
            self.mqtt_client.respond_properties_get(request_id, lst_service_property)
            return   
            
        #(2.3.2.3) 依次向负责当前服务的各个终端设备(terminal_ip)对应的南向队列发属性查询消息
        dict_prop_get={'msg_type':"prop_get",'request_id': request_id, 'service_id': service_id}
        for terminal_ip in dict_属性查询责任归属表:            
            dict_prop_get['props']=dict_属性查询责任归属表[terminal_ip]
            str_json_prop_get=json.dumps(dict_prop_get)
            try:
                dict_在线终端管道总表[terminal_ip]['south'].put( str_json_prop_get)               
                logger.info("网关下发到终端{}的南向管道属性查询消息：\n{}\n".format(terminal_ip,str_json_prop_get))
            except KeyError:    
                logger.info("终端{}的管道尚未创建，稍等后重试 ! \n".format(terminal_ip))    
         
        # (2.3.2.4) 依次查收各个终端设备对属性查询操作的结果应答,等待每个客户端时间不超过10s
        for terminal_ip in dict_属性查询责任归属表.keys():
            try: 
        
                str_json_propget_rsp=dict_在线终端管道总表[terminal_ip]['north_propget_rsp'].get(timeout=10)                         
                dict_propget_rsp=json.loads(str_json_propget_rsp)		
                if  (len(dict_propget_rsp) > 0 and dict_propget_rsp['request_id']==request_id ):
                         service_property.properties={**service_property.properties,
                                                         **(dict_propget_rsp["properties"])} 
                         logger.info("网关从终端设备{}的北向管道north_propget_rsp中读到对本次属性设置应答:{}\n\n". \
                                                                                  format( terminal_ip, str(dict_propget_rsp ) ))                        
            except  queue.Empty:                     
                logger.info("网关读终端{}的北向管道north_propget_rsp超时\n ! ! ".format(terminal_ip)) 

        #（2.3.3） 响应云平台,  查询属性操作情况       
        lst_service_property = [service_property]
        self.mqtt_client.respond_properties_get(request_id, lst_service_property)

    #(2.4)  定义实例方法property_post_relay,用于网关将设备端主动提交的属性向云端转发

    def property_post_relay(self): 
        while True:  #依次转发各个设备上发的prop_post消息（属性提交平台影子存储）
            service_property = ServiceProperty()
            for terminal_ip in  list(dict_在线终端管道总表.keys()):
                """
                   此处把"dict_在线终端管道总表.keys()"复制到列表中，是因为如果本线程正在直接迭代该字典期间，
                另一个终端正好上线，网关上该终端专用的receive_msg_from_term线程为其创建管道也要修改此字典，
                就会会抛出错误:"RuntimeError:dictionat changed during iteration"
                """
                try:
                    msg_prop_post=dict_在线终端管道总表[terminal_ip]['north_prop_post'].get(timeout=1)
                    #每隔1s检查一次当前上线终端设备的北向队列'north_prop_post'    
                    logger.info("网关从客户端{}北向管道north_prop_post读到属性提交消息{}\n\n". \
                                 format(terminal_ip,msg_prop_post))
                    
                    dict_prop_post=json.loads(msg_prop_post)
                    if  dict_prop_post.get('msg_type')=="prop_post":                        
                        service_property.service_id =dict_prop_post.get('service_id', '')
                        # 兼容两种终端上报格式：
                        #   嵌套：{"properties": {"fireStatus": false}}
                        #   扁平：{"fireStatus": false}
                        # 网关向云端提交时都必须是扁平属性。
                        properties = dict_prop_post.get('properties')
                        if isinstance(properties, dict):
                            service_property.properties = properties
                        else:
                            service_property.properties = {
                                key: value
                                for key, value in dict_prop_post.items()
                                if key not in ('msg_type', 'service_id')
                            }
                        lst_service_property = [service_property] 
                        logger.info("网关向云端转发属性提交消息{}\n\n". format(msg_prop_post))
                        self.mqtt_client.report_properties(lst_service_property ) #上报属性，影子存储
                except  queue.Empty:
                    pass
                except KeyError:    
                    logger.info("终端{}的管道尚未创建，稍等后重试 ! ".format(terminal_ip))