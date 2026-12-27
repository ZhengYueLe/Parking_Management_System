# include "cJSON.h"

cJSON* create_duties(cJSON* services[], const char* service_names[], int service_size);

cJSON* create_service(const char * prop_names[], int props_size, const char * command_names[], int commands_size);
