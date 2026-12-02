#include "app.h"
#include "main.h"
#include "tim.h"
#include "usart.h"
#include "clock_protocol.h"
#include "dashboard.h"
#include "dht11.h"
#include "seven_seg.h"
#include <stdio.h>
#include <string.h>

#define KEY_DEBOUNCE_MS 25U
#define RX_BUDGET 8U

/* 256 slots; 8-bit head/tail wrap naturally. Leave one slot empty.
   USART1 ISR is the only writer of head; main is the only writer of tail. */
static volatile uint8_t rx_head, rx_tail, rx_queue[256];
static volatile bool rx_alignment_lost;
static uint8_t rx_byte;
static uint8_t tx_queue[2048];
static unsigned tx_head, tx_tail;
static ClockProtocol protocol;
static volatile ClockDate clock_state = {0U, 1U, 1U, 6U, 0U, 0U, 0U};

typedef struct {
  uint32_t changed_ms;
  bool raw_down, stable_down;
} KeyState;
static KeyState keys[3];

/* Main-loop producer/consumer only. Never wait for the PC or the UART. */
static void send_line(const char *line)
{
  const unsigned size = sizeof(tx_queue);
  const unsigned length = (unsigned)strlen(line);
  if (length >= (tx_tail + size - tx_head - 1U) % size) return;
  for (unsigned i = 0; i < length; ++i) {
    tx_queue[tx_head] = (uint8_t)line[i];
    tx_head = (tx_head + 1U) % size;
  }
}

static void pump_tx(void)
{
  if (tx_tail != tx_head && __HAL_UART_GET_FLAG(&huart1, UART_FLAG_TXE)) {
    huart1.Instance->DR = tx_queue[tx_tail];
    tx_tail = (tx_tail + 1U) % sizeof(tx_queue);
  }
}

static void report_sensor(void)
{
  const DhtReading *r = DHT11_GetReading();
  char line[80];
  if (r->status == DHT11_OK) {
    const int t = r->last.temperature_tenths;
    const unsigned magnitude = (unsigned)(t < 0 ? -t : t);
    (void)snprintf(line, sizeof(line), "ENV,%s%u.%u,%u.%u\r\n",
      t < 0 ? "-" : "", magnitude / 10U, magnitude % 10U,
      r->last.humidity_tenths / 10U, r->last.humidity_tenths % 10U);
  } else {
    static const char *const names[] = {"WAITING", "OK", "TIMEOUT", "PULSE", "CHECKSUM", "DATA", "TIMER"};
    (void)snprintf(line, sizeof(line), "ERR,%s\r\n", names[r->status]);
  }
  send_line(line);
}

static uint32_t lock_irq(void)
{
  const uint32_t saved = __get_PRIMASK();
  __disable_irq();
  return saved;
}

static ClockDate clock_snapshot(void)
{
  const uint32_t saved = lock_irq();
  const ClockDate snapshot = clock_state;
  __set_PRIMASK(saved);
  return snapshot;
}

static void commit_packet(const ClockDate *candidate)
{
  const uint32_t saved = lock_irq();
  if (!rx_alignment_lost) {
    clock_state = *candidate;
    /* The new second starts at this write, not at the previous clock phase. */
    __HAL_TIM_SET_COUNTER(&htim6, 0U);
    __HAL_TIM_CLEAR_FLAG(&htim6, TIM_FLAG_UPDATE);
  }
  __set_PRIMASK(saved);
}

static void poll_uart(void)
{
  if (rx_alignment_lost) {
    const uint32_t saved = lock_irq();
    rx_tail = rx_head;
    protocol.position = 0U;
    rx_alignment_lost = false;
    __set_PRIMASK(saved);
    send_line("ERR,UART_RX\r\n");
  }
  for (unsigned n = 0U; n < RX_BUDGET; ++n) {
    const uint8_t tail = rx_tail;
    if (tail == rx_head) break;
    const uint8_t byte = rx_queue[tail];
    rx_tail = (uint8_t)(tail + 1U);
    ClockDate candidate;
    const ClockPacketResult result = ClockProtocol_Push(&protocol, byte, &candidate);
    char line[96];
    (void)snprintf(line, sizeof(line), "ACK,%u,%u\r\n", protocol.ack, protocol.position);
    send_line(line);
    if (result == CLOCK_ACCEPTED) {
      commit_packet(&candidate);
      if (rx_alignment_lost) {
        send_line("TIME,INVALID\r\n");
      } else {
        (void)snprintf(line, sizeof(line), "TIME,OK,%04u-%02u-%02uT%02u:%02u:%02u,%u\r\n",
          2000U + candidate.year, candidate.month, candidate.day,
          candidate.hour, candidate.minute, candidate.second, candidate.weekday);
        send_line(line);
      }
    } else if (result == CLOCK_REJECTED) {
      send_line("TIME,INVALID\r\n");
    }
  }
}

static void poll_keys(void)
{
  static GPIO_TypeDef *const ports[] = {KEY_HOUR_GPIO_Port, KEY_MINUTE_GPIO_Port, KEY_SECOND_GPIO_Port};
  static const uint16_t pins[] = {KEY_HOUR_Pin, KEY_MINUTE_Pin, KEY_SECOND_Pin};
  const uint32_t now = HAL_GetTick();
  for (unsigned i = 0U; i < 3U; ++i) {
    const bool down = HAL_GPIO_ReadPin(ports[i], pins[i]) == GPIO_PIN_RESET;
    KeyState *key = &keys[i];
    if (down != key->raw_down) {
      key->raw_down = down;
      key->changed_ms = now;
    } else if (down != key->stable_down && (uint32_t)(now - key->changed_ms) >= KEY_DEBOUNCE_MS) {
      key->stable_down = down;
      if (down) {
        const uint32_t saved = lock_irq();
        ClockDate adjusted = clock_state;
        Clock_Adjust(&adjusted, i);
        clock_state = adjusted;
        __set_PRIMASK(saved);
      }
    }
  }
}

void App_Init(void)
{
  DHT11_Init();
  __HAL_TIM_CLEAR_FLAG(&htim6, TIM_FLAG_UPDATE);
  __HAL_TIM_CLEAR_FLAG(&htim7, TIM_FLAG_UPDATE);
  if (HAL_TIM_Base_Start_IT(&htim6) != HAL_OK || HAL_TIM_Base_Start_IT(&htim7) != HAL_OK) {
    Error_Handler();
  }
  Dashboard_Init();
  const ClockDate snapshot = clock_snapshot();
  Dashboard_UpdateClock(&snapshot);
  Dashboard_UpdateSensor(DHT11_GetReading());
  if (HAL_UART_Receive_IT(&huart1, &rx_byte, 1U) != HAL_OK) Error_Handler();
  send_line("ERR,WAITING\r\n");
  if (DHT11_GetReading()->status == DHT11_TIMER_ERROR) report_sensor();
}

void App_Poll(void)
{
  poll_uart();
  pump_tx();
  poll_keys();
  const bool sensor_changed = DHT11_Poll();
  const ClockDate snapshot = clock_snapshot();
  Dashboard_UpdateClock(&snapshot);
  if (sensor_changed) {
    Dashboard_UpdateSensor(DHT11_GetReading());
    report_sensor();
  }
}

void HAL_UART_RxCpltCallback(UART_HandleTypeDef *uart)
{
  if (uart != &huart1) return;
  /* HAL calls its error callback after this one in the error path. Do not
     rearm here in that case: Receive_IT would clear the pending HAL error. */
  if (uart->ErrorCode != HAL_UART_ERROR_NONE) return;
  const uint8_t head = rx_head;
  const uint8_t next = (uint8_t)(head + 1U);
  if (next != rx_tail) {
    rx_queue[head] = rx_byte;
    rx_head = next;
  } else {
    rx_alignment_lost = true;
  }
  if (HAL_UART_Receive_IT(uart, &rx_byte, 1U) != HAL_OK) rx_alignment_lost = true;
}

void HAL_UART_ErrorCallback(UART_HandleTypeDef *uart)
{
  if (uart != &huart1) return;
  /* Discard the damaged stream in main; host must probe before the next date. */
  rx_alignment_lost = true;
  if (uart->RxState == HAL_UART_STATE_READY) {
    (void)HAL_UART_Receive_IT(uart, &rx_byte, 1U);
  }
}

void HAL_TIM_PeriodElapsedCallback(TIM_HandleTypeDef *tim)
{
  if (tim->Instance == TIM6) {
    ClockDate next = clock_state;
    Clock_NextSecond(&next);
    clock_state = next;
  } else if (tim->Instance == TIM7) {
    const ClockDate snapshot = clock_snapshot();
    SevenSeg_Scan(&snapshot);
  }
}

void HAL_GPIO_EXTI_Callback(uint16_t pin)
{
  if (pin == DHT11_DATA_Pin) DHT11_OnEdge();
}
