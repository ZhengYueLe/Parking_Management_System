# STM32 CubeMX 配置指南

> 目标芯片：STM32F103ZET6（正点原子战舰 V3，LQFP144）
> 工具链：STM32CubeMX + MDK-ARM V5.27，HAL 库

**新建工程与时钟**

新建工程时选 `STM32F103ZETx`。`SYS → Debug` 选 **Serial Wire**，先配这一项，否则 SWD 可能被复用。`RCC → HSE` 选 **Crystal/Ceramic Resonator**。

时钟树配置：HSE 8 MHz → PLL ×9 → **HCLK 72 MHz**；APB1 分频 `/2`，APB2 分频 `/1`，ADC 分频 `/6`（12 MHz）。

**串口与 DMA**

USART1：Asynchronous，PA9/PA10，**115200-8-N-1**，用于 printf 调试日志。

USART3：Asynchronous，PB10/PB11，**115200-8-N-1**，接 ATK-MW8266。

USART3 的 DMA Settings 中添加 `USART3_RX` → **DMA1 Channel 3**，方向 Peripheral To Memory，Mode 为 **Normal**，内存地址自增；NVIC Settings 勾选 **USART3 global interrupt** 和 **DMA1 channel3 global interrupt**。

**ADC**

ADC1 IN1（PA1）接 MQ-2 烟雾 AO，ADC3 IN6（PF8）接板载光敏 LS1。

两路参数相同：Number Of Conversion = 1，Continuous Conversion Mode = Disabled，Scan Conversion Mode = Disabled，Sampling Time = **239.5 Cycles**。

**引脚重映射（TIM3）**

LED0 接在 PB5，而 STM32F103 的 TIM3_CH2 默认在 PA7，因此需要用定时器引脚重映射。TIM3 的引脚对应关系如下（RM0008 §9.3.7）：

| 通道 | 无重映射 | 部分重映射 | 完全重映射 |
|:---:|:---:|:---:|:---:|
| CH1 | PA6 | PB4 | PC6 |
| CH2 | PA7 | PB5 | PC7 |
| CH3 | PB0 | PB0 | PC8 |
| CH4 | PB1 | PB1 | PC9 |

本次选 **部分重映射**（TIM3_REMAP[1:0] = 10b），让 TIM3_CH2 从 PB5 输出。完全重映射的 TIM3_CH2 在 PC7，接不到 LED0。CubeMX 中启用 TIM3_CH2 后，把该通道引脚指定为 PB5，即对应这组部分重映射。

**环境灯 PWM（TIM3）**

环境灯 LED0 由 **TIM3_CH2** 的 PWM 输出控制亮度，LightMonitor 的 `lightBrightness` 对应这一路。TIM3 的 Channel2 选 **PWM Generation CH2**，引脚为 PB5。

参数：Prescaler = 71，Counter Period = 999（1 kHz），auto-reload preload = Enable，CH2 Pulse = 0，PWM mode 1，CH Polarity = **Low**。LED0 低电平点亮，设为 Low 极性后 CCR 越大越亮；ARR=999 时亮度 0~100 映射到 `CCR = 亮度 × 10`（0~1000，0 为熄灭）。

本次只启用 CH2。重映射表中 PB4 的 CH1、PB0 的 CH3、PB1 的 CH4 都不启用；PB0 是 LCD 背光，尤其不要占用。警报灯 LED1（PE5）不参与调光，保持 GPIO 输出即可。

**道闸舵机 PWM（TIM8）**

TIM8 的 Channel1 选 **PWM Generation CH1**，引脚为 PC6。

参数：Prescaler = 71，Counter Period = 19999，auto-reload preload = Enable，CH1 Pulse = 500，PWM mode 1，CH Polarity = High。

计数频率 1 MHz，周期 20 ms（50 Hz）；代码中占空比 500 对应落杆，1500 对应抬杆。

**GPIO**

环境灯 LED0 已改用 TIM3_CH2 PWM，不再配置为 GPIO。其余输出引脚：

| 引脚 | User Label | 模式与上下拉 | 初始电平 | 用途 |
|:---:|:---|:---|:---:|:---|
| PE5 | `LED1_ALARM` | Output Push Pull / No pull | High | 报警指示（板载 LED） |
| PB8 | `BEEP_ALARM` | Output Push Pull / No pull | Low | 蜂鸣器 |
| PF6 | `RELAY_LIGHT` | Output Push Pull / No pull | Low | 外接照明继电器（可选） |
| PG11 | `DHT11_DQ` | Output Push Pull / Pull-up / High speed | High | DHT11 单总线 |

输入引脚：

| 引脚 | User Label | 模式与上下拉 | 用途 |
|:---:|:---|:---|:---|
| PC0 | `FLAME_DO` | GPIO_EXTI0 / Pull-up | 火焰传感器 DO，高电平触发 |
| PC1 | `SMOKE_DO` | GPIO_EXTI1 / Pull-up | MQ-2 烟雾 DO，低电平触发 |
| PE4 | `KEY0` | GPIO_EXTI4 / Pull-up | 本地抬杆按键 |
| PE3 | `KEY1` | GPIO_EXTI3 / Pull-up | 消警 |
| PE2 | `KEY2` | GPIO_EXTI2 / Pull-up | 报警按键（模拟火警） |

PC0 为上升沿触发，其余为下降沿触发；在 NVIC 中使能 EXTI0、EXTI1、EXTI2、EXTI3、EXTI4 中断，回调函数里只置事件标志，计时与闪烁在主循环处理。

PC2/PC3/PC4/PC5（原红外模块）保持未配置。LCD/FSMC 相关引脚 PB0、PD0/1/4/5/8/9/10/14/15、PE7~15、PG0、PG12 也保持未配置，由 `lcd_init()` 自行初始化。

**Project Manager**

Project Name 填 `SmartParking_STM32`，路径用纯英文，Application Structure 选 **Advanced**，Toolchain / IDE 选 **MDK-ARM V5.27**。

Code Generator 选 **Copy all used libraries into the project folder**，勾选 **Generate peripheral initialization as a pair of .c/.h files** 和 **Keep User Code when re-generating**。

Minimum Heap Size 改为 **0x1000**，Minimum Stack Size 改为 **0x800**。

**生成后**

在 `Core/Inc/stm32f1xx_hal_conf.h` 中取消 `HAL_SRAM_MODULE_ENABLED` 的注释（TFT-LCD 的 FSMC 依赖它）。

在 `Core/Src/main.c` 的 USER CODE 区接入业务：包含 `main_user.h`，`USER CODE BEGIN 2` 中调用 `App_Init()`，`USER CODE BEGIN 3` 中调用 `App_Loop()`。

LED0 改用 PWM 后，业务代码里原来的 LED0 GPIO 写操作要改为 TIM3_CH2 PWM：启动通道，并按 `lightBrightness` 更新 CCR；否则灯不会随亮度变化。

Wi-Fi 名称、密码和网关地址在 `UserCode/app_config.h` 中修改。
