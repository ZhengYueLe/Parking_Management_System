'''
作者：张后旗
版本：2.3
时间：2026-12-2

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
import os
import sys
import inspect
import traceback

from GatewayController import *

logging.basicConfig(
    level=logging.INFO,
    format="\033[34m%(asctime)s\033[0m - %(threadName)s - "
           "%(filename)s[%(funcName)s] - %(levelname)s: %(message)s",
    force=True,
)
logger = logging.getLogger(__name__)

#5.  自定义函数_async_raise
#功能：强制终止线程 ，用于处理终端设备重新启动时，终止重启之前失效了套接字的线程
#参数tid：线程id
#参数exctype：终止异常类型

def _async_raise(tid, exctype): 
#raises the exception, performs cleanup if needed
    tid = ctypes.c_long(tid)
    if not inspect.isclass(exctype):
        exctype = type(exctype)
    res = ctypes.pythonapi.PyThreadState_SetAsyncExc(tid, ctypes.py_object(exctype))
    if res == 0:
        # 终端重连时旧线程可能已经自行结束；跳过即可，不能让网关主线程崩溃。
        logger.warning("待清理线程已经结束，跳过线程清理: tid=%s", tid)
        return False
    if res != 1:
    # if it returns a number greater than one, you're in trouble,
    # and you should call it again with exc=NULL to revert the effect
        ctypes.pythonapi.PyThreadState_SetAsyncExc(tid, None)
        logger.warning("线程清理异常，已回滚: tid=%s", tid)
        return False
    return True



#6. 主模块主干程序  

if __name__ == '__main__':
    #(6.1) 初始化变量定义
  
    #(6.1.4) 在网关端创建TCP服务器套接字(接待员)，用于和终端设备(STM32/JETSON)进行通信   
    #  a)  创建tcp服务端套接字

    skt_tcp_receptionist = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    #参数：socket.AF_INET代表IPV4类型；socket.SOCK_STREAM代表TCP传输协议
   
    #  b)  设置端口号复用
    '''
    让程序退出端口号立即释放(否则程序结束后30秒至几分钟内，端口一直被占用)，
    这是TCP的为了保证传输可靠性的机制。    
    '''
    skt_tcp_receptionist.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, True)  
 
    #  c)  设置网络服务程序端口号，若侦听本机所有IP地址，可以省略IP地址。
    skt_tcp_receptionist.bind(("", 8086)) 
      
    #  d)  设置监听数量
    # 设置服务端可以接受的TCP连接的最大数目（最多允许与多少个终端设备STM32/JETSON建立TCP连接）
    skt_tcp_receptionist.listen(10)           
    
   #(6.2) 连接华为云物联网平台
    #连接成功后，网关便扮演了MQTT客户端(物联网平台扮演MQTT服务器)角色
   #(6.2.1)准备自己的连接参数
    server_uri = "9f5d47fdf1.st1.iotda-device.cn-east-3.myhuaweicloud.com"
    port = 8883
    device_id = "6b23a717e094d615928d2482_parkingIot_controller_1"
    secret = "ba3931e896e69f824ec3b096cd269451"
    iot_ca_cert_path = "./root.pem"
     
    #(6.2.2)准备自己的连接参数
    gtw_1 = GatewayController(server_uri=server_uri,
                                   port=port,
                                   device_id=device_id,
                                   secret=secret,
                                   iot_cert_file_path=iot_ca_cert_path)

    #(6.2.3)启动网关设备连接华为云物联网平台
     
    gtw_1.connect_huawei_aiot()
    ''' 
    该函数创建两个子线程,MQTT_KeepAlive子线程用于MQTT连接保活,
    MQTT_Client用于与云端通信并处理云端下发的消息）
    '''
    #(6.3) 创建网关属性提交中继线程
    '''
    该线程轮询各个在线设备北向属性提交管道，每次检测到中断提交的属性，
    立即向华为云平台提交，让云平台影子存储

    '''
    thd_property_post_relay= \
                Thread(target=gtw_1.property_listener.property_post_relay, args=())
    thd_property_post_relay.daemon=True
            #设置为守护线程（主线程关闭后，子线程也跟着关闭）
    thd_property_post_relay.start()
    

    #(6.4) 读取"在线终端职责总表"字典
    '''
          若终端设备已经TCP连接了网关，重新启动网关时，需要通过"在线终端职责总表.json"文件更新"在线终端职责总表"
    '''
    if os.path.exists("在线终端职责总表.json"):
        with open("在线终端职责总表.json", "r", encoding="utf-8") as f:
            dict_在线终端职责总表.clear()
            dict_在线终端职责总表.update(json.load(f))
            logger.info("加载'在线终端职责总表'成功!\n")
           

    #(6.5)主循环
    
    try:   
          
        while True:
            #（6.5.1）  等待客户端建立连接请求               
            skt_server, tup_client = skt_tcp_receptionist.accept()
            
            '''
                招待员套结字等待客户端(STM32/JETSON)发起连接的请求。没有客户端请求时，
           本线程阻塞;当客户端发起TCP连接请求时，OS唤醒本线程（退出阻塞态，进入就绪态，
           进而被CPU调度运行）。如果条件满足，则创建TCP连接，返回(创建)一个
           服务员套结字skt_server和客户端标识二元组tup_client（ip地址和tcp端口号）。

                 skt_tcp_receptionist(相当于酒店前台接待员)是运行在服务器端，专门
            守候客户端（终端设备，如STM32，Jetson等）的到来。每来一个客户端请求，
            OS便唤醒本线程，skt_tcp_receptionist.accept()方法便创建一个TCP连接，
            并为该客户创建一个具体负责通信数据传输的套接字skt_server（服务员）。

                skt_tcp_receptionist套接字，只负责接待客户端连接请求以及建立TCP连接，
            不负责与客户端通信。消息的收发由新套接字skt_server负责。           
            输出结果1: skt_server 专门和客户端通信的套接字
            输出结果2: tup_client  客户端的ip地址和端口号：          
            '''
            
            logger.info("网关新建一个设备连接，客户的ip地址为:{}".format(tup_client[0]))

            #（6.5.2） 处理终端设备重新启动导致的故障
            '''
                  若终端设备已经TCP连接了网关，当终端设备重启时，会重新发起连接，网关设备重新为该设备创建新的套接字，而重启前的
            原先thd_receive_msg_from_term线程、原先thd_send_msg_to_term线程中
            套接字端口号参数失效，但这两个线程依然存在，依然会被调度。

                  一旦原先thd_receive_msg_from_term线程被调度，当执行其中
            str_recv_data = skt_server_x.recv(4096)语句时便会抛出异常
            ConnectionResetError: [Errno 104] Connection reset by peer；

                 一旦原先thd_receive_msg_from_term线程被调度当执行其中
            skt_server_x.send(str_msg_gtw_to_dev.encode(encoding='utf-8'))
            语句时便会抛出异常broken pip。

                 一般情况下，重启终端设备IP地址不会改变，仅套接字端口号发生改变。为此，需要检测
            新连接的IP地址是否已经存在于字典dict_面向在线终端收发线程总表键中，若存在，说明该TCP连接
            是设备重启而新建的，需要终止重启之前的为本终端设备服务的那两个线程，同时删除相应的南向/北向队列
            '''
            terminal_ip=tup_client[0]
            if  terminal_ip  in  dict_面向在线终端收发线程总表.keys(): 
            #如果新连接的IP地址在dict_面向在线终端收发线程总表.keys()已经存在（说明这是终端设备重新启动后新建的TCP连接）
                
                lst_overdue_serverthds=dict_面向在线终端收发线程总表[terminal_ip]
                #获取终端设备重新启动之前的两个线程的id，并删除过期（端口号已失效）的两个线程

                print('拟删除套接字已失效的两个线程的ID:',lst_overdue_serverthds)

                _async_raise(lst_overdue_serverthds[0], SystemExit)
                #删除客户端重启前服务于自己的过期线程thd_receive_msg_from_term

                _async_raise(lst_overdue_serverthds[1], SystemExit)
                #删除客户端重启前服务于自己的过期线程thd_send_msg_to_term

                dict_面向在线终端收发线程总表.pop(terminal_ip)
                #移除STM32重启前dict_面向在线终端收发线程总表中服务于过期的线程登记信息。

           #（6.5.3） 创建网关从终端设备(STM32、JETSON)的接收消息线程。
          
            thd_receive_msg_from_term= \
                Thread(target=gtw_1.receive_msg_from_term, args=(skt_server, tup_client))
            thd_receive_msg_from_term.daemon=True
            #设置为守护线程（主线程关闭后，子线程也跟着关闭）
            
           #（6.5.4） 创建网关发送消息到终端(STM32、JETSON)的线程。
            thd_send_msg_to_term= \
                Thread(target=gtw_1.send_msg_to_term, args=(skt_server, tup_client))
            thd_send_msg_to_term.daemon=True
            
           #（6.5.5） 开启负责新连接的消息收/发线程（线程初始处于就绪态，等着被CPU调度）
            thd_receive_msg_from_term.start()
            thd_send_msg_to_term.start()

           #（6.5.6） 记录并显示网关对每台终端(STM32、JETSON)收发线程的ID和终端IP
            lst_new_serverthds=[thd_receive_msg_from_term.ident, \
                                              thd_send_msg_to_term.ident ]
            dict_面向在线终端收发线程总表[terminal_ip]=lst_new_serverthds                   
            logger.info('网关服务于新客户{}连接的一对消息收发线程ID为{}:'. \
                                    format(terminal_ip,lst_new_serverthds))

    except KeyboardInterrupt:
        print("设备端释放MQTT连接，主线程结束！")
        sys.exit()