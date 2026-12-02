/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file           : main.c
  * @brief          : Main program body
  ******************************************************************************
  */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "main.h"
#include "tim.h"
#include "gpio.h"

/* Private includes ----------------------------------------------------------*/
/* USER CODE BEGIN Includes */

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
volatile uint8_t key_event = 0;      // 按键候选事件标志
volatile uint32_t app_ms = 0;        // 1ms 应用节拍

// 灯效状态和按键状态枚举
typedef enum {
    MODE_ALWAYS_ON = 0,
    MODE_BLINK,
    MODE_BREATH
} led_mode_t;

typedef enum {
    KEY_IDLE = 0,
    KEY_DEBOUNCE_PRESS,
    KEY_WAIT_RELEASE,
    KEY_DEBOUNCE_RELEASE
} key_state_t;
/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
void SystemClock_Config(void);
/* USER CODE BEGIN PFP */

/* USER CODE END PFP */

/* Private user code ---------------------------------------------------------*/
/* USER CODE BEGIN 0 */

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
  MX_TIM6_Init();
  MX_TIM10_Init();
  
  /* USER CODE BEGIN 2 */
  HAL_TIM_PWM_Start(&htim10, TIM_CHANNEL_1); // 启动 TIM10 PWM 输出
  HAL_TIM_Base_Start_IT(&htim6);             // 启动 TIM6 1ms 中断
  /* USER CODE END 2 */

  /* Infinite loop */
  /* USER CODE BEGIN WHILE */
  led_mode_t mode = MODE_ALWAYS_ON;
  key_state_t key_state = KEY_IDLE;
  uint32_t key_t0 = 0;
  uint32_t last_blink_ms = 0;
  uint32_t last_led_ms = 0;
  uint16_t ccr = 800;
  int8_t breath_dir = -1;

  // 初始化 PWM 为常亮状态 (CCR=800)
  __HAL_TIM_SET_COMPARE(&htim10, TIM_CHANNEL_1, ccr);

  while (1)
  {
    uint32_t now = app_ms;

    /* --- 1. 按键消抖与模式切换逻辑 --- */
    // 使用短临界区取走按键事件
    uint8_t current_event;
    __disable_irq();
    current_event = key_event;
    key_event = 0;
    __enable_irq();

    if (current_event) {
        if (key_state == KEY_IDLE) {
            key_state = KEY_DEBOUNCE_PRESS;
            key_t0 = now;
        }
    }

    switch (key_state) {
    case KEY_DEBOUNCE_PRESS:
        if (now - key_t0 >= 20) { // 20ms 消抖
            if (HAL_GPIO_ReadPin(GPIOE, GPIO_PIN_0) == GPIO_PIN_RESET) { // 确认为低电平按下
                mode = (mode + 1) % 3; // 切换模式
                // 切换时重置各个模式的状态
                if (mode == MODE_ALWAYS_ON) {
                    ccr = 800;
                    __HAL_TIM_SET_COMPARE(&htim10, TIM_CHANNEL_1, ccr);
                } else if (mode == MODE_BLINK) {
                    ccr = 800;
                    __HAL_TIM_SET_COMPARE(&htim10, TIM_CHANNEL_1, ccr);
                    last_blink_ms = now;
                } else if (mode == MODE_BREATH) {
                    ccr = 0;
                    breath_dir = 1;
                    __HAL_TIM_SET_COMPARE(&htim10, TIM_CHANNEL_1, ccr);
                    last_led_ms = now;
                }
                key_state = KEY_WAIT_RELEASE;
            } else {
                key_state = KEY_IDLE; // 误触发
            }
        }
        break;

    case KEY_WAIT_RELEASE:
        if (HAL_GPIO_ReadPin(GPIOE, GPIO_PIN_0) == GPIO_PIN_SET) { // 按键松开
            key_state = KEY_DEBOUNCE_RELEASE;
            key_t0 = now;
        }
        break;

    case KEY_DEBOUNCE_RELEASE:
        if (now - key_t0 >= 20) { // 20ms 释放消抖
            if (HAL_GPIO_ReadPin(GPIOE, GPIO_PIN_0) == GPIO_PIN_SET) {
                key_state = KEY_IDLE; // 真正回到空闲
            } else {
                key_state = KEY_WAIT_RELEASE; // 误触发抖动，继续等待释放
            }
        }
        break;

    default:
        break;
    }

    /* --- 2. 三种灯效状态机 --- */
    switch (mode) {
    case MODE_ALWAYS_ON:
        // 常亮，CCR 保持 800，无需操作
        break;

    case MODE_BLINK:
        // 每 500ms 翻转一次
        if (now - last_blink_ms >= 500) {
            last_blink_ms += 500;
            ccr = (ccr == 0) ? 800 : 0;
            __HAL_TIM_SET_COMPARE(&htim10, TIM_CHANNEL_1, ccr);
        }
        break;

    case MODE_BREATH:
        // 每 5ms 更新一次
        if (now - last_led_ms >= 5) {
            last_led_ms += 5;
            if (breath_dir > 0) { // 变亮
                ccr += 4;
                if (ccr >= 800) {
                    ccr = 800;
                    breath_dir = -1; // 转为变暗
                }
            } else { // 变暗
                if (ccr >= 4) ccr -= 4;
                else ccr = 0;
                
                if (ccr == 0) {
                    breath_dir = 1; // 转为变亮
                }
            }
            __HAL_TIM_SET_COMPARE(&htim10, TIM_CHANNEL_1, ccr);
        }
        break;
    }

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

  /** Configure the main internal regulator output voltage
  */
  __HAL_RCC_PWR_CLK_ENABLE();
  __HAL_PWR_VOLTAGESCALING_CONFIG(PWR_REGULATOR_VOLTAGE_SCALE1);

  /** Initializes the RCC Oscillators according to the specified parameters
  * in the RCC_OscInitTypeDef structure.
  */
  RCC_OscInitStruct.OscillatorType = RCC_OSCILLATORTYPE_HSE;
  RCC_OscInitStruct.HSEState = RCC_HSE_ON;
  RCC_OscInitStruct.PLL.PLLState = RCC_PLL_ON;
  RCC_OscInitStruct.PLL.PLLSource = RCC_PLLSOURCE_HSE;
  RCC_OscInitStruct.PLL.PLLM = 4;
  RCC_OscInitStruct.PLL.PLLN = 168;
  RCC_OscInitStruct.PLL.PLLP = RCC_PLLP_DIV2;
  RCC_OscInitStruct.PLL.PLLQ = 4;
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
  RCC_ClkInitStruct.APB1CLKDivider = RCC_HCLK_DIV4;
  RCC_ClkInitStruct.APB2CLKDivider = RCC_HCLK_DIV2;

  if (HAL_RCC_ClockConfig(&RCC_ClkInitStruct, FLASH_LATENCY_5) != HAL_OK)
  {
    Error_Handler();
  }
}

/* USER CODE BEGIN 4 */
// 按键外部中断回调（只记录事件，不阻塞）
void HAL_GPIO_EXTI_Callback(uint16_t GPIO_Pin)
{
    if (GPIO_Pin == GPIO_PIN_0) {
        key_event = 1; 
    }
}

// 定时器更新中断回调（为应用提供 1ms 节拍）
void HAL_TIM_PeriodElapsedCallback(TIM_HandleTypeDef *htim)
{
    if (htim->Instance == TIM6) {
        app_ms++;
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

#ifdef USE_FULL_ASSERT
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