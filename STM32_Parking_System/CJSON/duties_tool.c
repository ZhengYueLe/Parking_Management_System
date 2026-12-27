#include "duties_tool.h"
/*
为了更加便捷的构造出职责字典，封装成以下两个函数
cJSON* create_duties(cJSON* services[], const char* service_names[], int service_count) {...} service_count表示有几个服务名
 返回一个职责字典
cJSON* create_service(cJSON* props_arr, cJSON* commands_arr){...}
 返回服务
*/
cJSON* create_duties(cJSON* services[], const char* service_names[], int service_size) {
	if (services == NULL || service_names == NULL) return NULL;
	cJSON * json_duties = cJSON_CreateObject();
	cJSON_AddItemToObject(json_duties, "msg_type", cJSON_CreateString("dev_duties"));
	for (int i = 0; i < service_size; i++) {
		cJSON_AddItemToObject(json_duties, service_names[i], services[i]);
	}
	return json_duties;
}

cJSON* create_service(const char * prop_names[], int props_size, const char * command_names[], int commands_size) {
	if (prop_names == NULL || command_names == NULL) return NULL;
	cJSON * json_service = cJSON_CreateObject();
	cJSON * props_arr = cJSON_CreateArray();
	cJSON * commands_arr = cJSON_CreateArray();
	
	for (int i = 0; i < props_size; i++) {
		cJSON_AddItemToArray(props_arr, cJSON_CreateString(prop_names[i]));
	}
	for (int i = 0; i < commands_size; i++) {
		cJSON_AddItemToArray(commands_arr, cJSON_CreateString(command_names[i]));
	}
	
	cJSON_AddItemToObject(json_service, "props", props_arr);
	cJSON_AddItemToObject(json_service, "commands", commands_arr);
	return json_service;
}
