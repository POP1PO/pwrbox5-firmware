/******************************************************************************
 *
 * pwrctl_teensy.ino  -  v5.1.1
 *
 * Firmware de la caja de control de alimentación PwrBox5 (Teensy LC).
 * Conmuta 8 salidas de 12 V y mide corriente por puerto, tensión de entrada,
 * amperios-hora y temperatura.
 *
 * Diseño, hardware y firmware original (v5.0.3): David Allmon
 *   https://davidallmon.com/projects/pwrbox/pwrbox5
 * Revisión v5.1.x: Roberto Ferrando
 *
 * Cambios respecto a la 5.0.3 (el protocolo sigue siendo compatible):
 *  - EEPROM: se comprueba la firma; una EEPROM vacía ya no enciende los
 *    8 puertos al arrancar. Búsqueda de la última copia tolerante al
 *    desbordamiento del número de secuencia. Se inicializa la librería.
 *  - ERA# también pone a cero las opciones en RAM.
 *  - Temporizadores inmunes al desbordamiento de millis() (49,7 días).
 *  - PAH# ahora responde (y permite fijar el acumulador).
 *  - PWR/PWA rechazan el canal 8 (solo medida); se aceptan 0/1, ON/OFF,
 *    TRUE/FALSE.
 *  - Lectura serie sin bloqueos y sin desbordar el buffer; se ignoran '\r'.
 *  - Corriente: promediado por hardware (16 muestras), corrección automática
 *    del desfase de cero aprendida mientras el puerto está apagado, y los
 *    puertos apagados informan 0 A. ADC? sigue dando el valor en bruto.
 *  - Sin 12 V en la entrada (menos de 6 V) todas las corrientes valen 0.
 *  - Amperios-hora integrados con el tiempo real transcurrido.
 *  - Tiempo de funcionamiento sin límite de 255 horas.
 *  - No hace falta modificar boards.txt: los decimales se formatean sin
 *    printf("%f").
 *  - Nuevo comando ALL? que devuelve todas las medidas en una línea.
 *
 * Protocolo: una línea ASCII por comando terminada en '\n'.
 *   CCC#n:v  fijar    CCC?n  leer    Respuesta: OK | OK:valor | ER:motivo
 *
 *   PWR#n:v / PWR?n   Salida n (0-7) encendida/apagada
 *   PWA#n:v / PWA?n   Arranque automático de la salida n (0-7)
 *   PWC?n             Corriente del canal n (0-8; 8 = Pi), A
 *   PAH#n:v / PAH?n   Amperios-hora del canal n (0-8)
 *   CUR?              Corriente total, A
 *   AHT?              Amperios-hora totales
 *   VIN?              Tensión de entrada, V
 *   TMP?              Temperatura del microcontrolador, °C
 *   RNT?              Tiempo de funcionamiento HHH:MM:SS
 *   CLR#              Pone a cero tiempo y acumuladores
 *   ERA#              Borra la EEPROM (tarda unos 5 s)
 *   ADC?n             Lectura en bruto del ADC del canal n
 *   VER?              Versión del firmware
 *   SPR# / EPR#       Activa / desactiva la protección por watchdog
 *   WDG#              Aviso de vida del watchdog
 *   PCN#              Reinicio por corte de alimentación del Pi
 *   ALL?              OK:estado,opciones,c0,...,c8,vin,tmp,aht,cur
 *                     (estado y opciones: máscara de bits decimal 0-255)
 *
 *****************************************************************************/

#include <Wire.h>
#include "SparkFun_External_EEPROM.h"
#include <InternalTemperature.h>

#define FW_VERSION "5.1.1"

// ---------------------------------------------------------------------------
// Formato de los mensajes
// ---------------------------------------------------------------------------
#define CMD_TYPE  3     // '#' fijar, '?' leer
#define CMD_PORT  4     // un dígito
#define CMD_SEP   5     // ':'
#define CMD_VALUE 6

#define CMD_BUFFER_SIZE 48
#define RSP_BUFFER_SIZE 160

// ---------------------------------------------------------------------------
// Canales
// ---------------------------------------------------------------------------
#define NUM_SWITCHED 8          // salidas conmutables 0-7
#define NUM_CHANNELS 9          // + canal 8: consumo del Pi (solo medida)
#define PI_CHANNEL   8

// ---------------------------------------------------------------------------
// Temporización
// ---------------------------------------------------------------------------
#define AMP_PERIOD_MS       2500UL
#define EPR_PERIOD_MS      15000UL
#define CLOCK_PERIOD_MS     1000UL
#define WATCHDOG_TIMEOUT_S    60UL
#define POWER_CYCLE_PULSE_MS   5

// ---------------------------------------------------------------------------
// EEPROM externa: cola circular de registros de 8 bytes (8 kB = 1024)
// ---------------------------------------------------------------------------
#define EEPROM_SIZE    8192UL
#define EPR_PAGE_SIZE  8
#define QUEUE_ENTRIES  ((uint16_t)(EEPROM_SIZE / EPR_PAGE_SIZE))
#define EPR_SIGNATURE  0x0dca

// ---------------------------------------------------------------------------
// Conversión del ADC (referencia externa de 1,402 V, 12 bits)
// ---------------------------------------------------------------------------
#define V_REF            1.402f
#define ADC_COUNTS       4096.0f
#define SENSE_FACTOR     8200.0f
#define ADC_AVERAGING    16

const float ADU2AMPS  = (V_REF / ADC_COUNTS) / 1000.0f * SENSE_FACTOR;
const float ADU2VOLTS = 16.61f / ADC_COUNTS;

#define AMPS_NOISE_FLOOR  0.005f    // por debajo, 0 A (por canal)
#define AMPS_TOTAL_FLOOR  0.035f    // por debajo, no suma al total
#define OFFSET_MAX_ADU    120.0f    // límite del desfase aprendido (~0,4 A)
#define OFFSET_ALPHA      0.1f      // suavizado del aprendizaje del desfase
#define VIN_PRESENT_MIN   6.0f      // por debajo se considera que no hay 12 V

// ---------------------------------------------------------------------------
// Pines
// ---------------------------------------------------------------------------
const uint8_t power_pins[NUM_SWITCHED]       = {0, 1, 2, 3, 4, 5, 6, 7};
const uint8_t current_pwr_pins[NUM_CHANNELS] = {A0, A1, A4, A5, A6, A7, A8, A9, A11};
const uint8_t voltage_pin     = A10;
const uint8_t power_cycle_pin = 8;
const uint8_t i2c_sda_pin     = 17;
const uint8_t i2c_scl_pin     = 16;

// Multiplicadores de calibración de cada canal (del original)
const float calibration_mult_pwr[NUM_CHANNELS] = {
    1.201207243f, 1.254201681f, 1.245826377f, 1.276186404f, 1.153400309f,
    1.196872494f, 1.207035989f, 1.300653595f, 1.271876272f
};

// ---------------------------------------------------------------------------
// Registro guardado en EEPROM (mismo formato que la 5.0.3: se conservan
// los ajustes que ya tengas guardados)
// ---------------------------------------------------------------------------
struct Epr_Data {
    uint16_t seq_no;
    uint16_t sig;
    uint8_t  options;
    uint8_t  spare[3];
};

ExternalEEPROM eeprom;
bool     eeprom_ok      = false;
bool     epr_data_dirty = false;
uint16_t last_sequence_no = 0;
uint16_t queue_tail       = 0;

// ---------------------------------------------------------------------------
// Estado
// ---------------------------------------------------------------------------
uint8_t state   = 0;    // bit n = salida n encendida
uint8_t options = 0;    // bit n = salida n arranca encendida

float  current_pwr[NUM_CHANNELS];
float  offset_adu[NUM_CHANNELS];
bool   offset_known[NUM_CHANNELS];
double ah_pwr[NUM_CHANNELS];
float  voltage = 0.0f;

uint32_t last_amp_ms   = 0;
uint32_t last_epr_ms   = 0;
uint32_t last_clock_ms = 0;
uint32_t clock_seconds = 0;     // segundos desde el arranque (watchdog)
uint32_t run_seconds   = 0;     // tiempo de funcionamiento (CLR# lo pone a 0)
uint32_t watchdog_deadline = 0;
bool     in_protection = false;

char    cmd_buffer[CMD_BUFFER_SIZE];
uint8_t cmd_len = 0;
bool    cmd_overflow = false;
char    rsp_buffer[RSP_BUFFER_SIZE];

/******************************************************************************
 * Salida estándar de la libc
 *
 * Con el núcleo Teensy 1.62 (gcc 15) el Teensy LC no define _write, y alguna
 * parte de la libc la necesita al enlazar. Se envía al USB serie.
 *****************************************************************************/

extern "C" int _write(int fd, const char *buf, int len) {
    if ((fd == 1 || fd == 2) && buf && len > 0) {
        Serial.write((const uint8_t *)buf, (size_t)len);
        return len;
    }
    return -1;
}

/******************************************************************************
 * Utilidades de respuesta
 *****************************************************************************/

// Escribe 'v' con 'dec' decimales sin usar printf("%f").
static char *fmt_float(char *out, size_t n, float v, uint8_t dec) {
    if (v != v) v = 0.0f;                       // NaN
    if (v > 1.0e6f)  v = 1.0e6f;
    if (v < -1.0e6f) v = -1.0e6f;
    bool neg = v < 0.0f;
    if (neg) v = -v;
    uint32_t mult = 1;
    for (uint8_t i = 0; i < dec; ++i) mult *= 10;
    uint32_t scaled = (uint32_t)(v * (float)mult + 0.5f);
    if (scaled == 0) neg = false;
    unsigned long ip = scaled / mult;
    unsigned long fp = scaled % mult;
    if (dec)
        snprintf(out, n, "%s%lu.%0*lu", neg ? "-" : "", ip, (int)dec, fp);
    else
        snprintf(out, n, "%s%lu", neg ? "-" : "", ip);
    return out;
}

static void reply_ok() {
    Serial.print("OK\n");
}

static void reply_err(const char *why) {
    Serial.print("ER:");
    Serial.print(why);
    Serial.print('\n');
}

static void reply_text(const char *text) {
    Serial.print("OK:");
    Serial.print(text);
    Serial.print('\n');
}

static void reply_float(float v, uint8_t dec) {
    char num[24];
    reply_text(fmt_float(num, sizeof(num), v, dec));
}

/******************************************************************************
 * EEPROM
 *****************************************************************************/

static bool entry_valid(const Epr_Data &e) {
    return e.sig == EPR_SIGNATURE;
}

static void read_entry(uint16_t i, Epr_Data &e) {
    eeprom.get((uint32_t)i * EPR_PAGE_SIZE, e);
}

// Busca el último registro válido. Los registros se escriben de forma
// consecutiva en una cola circular, así que el más reciente es el que no va
// seguido de su sucesor (secuencia + 1). Funciona aunque la secuencia de
// 16 bits dé la vuelta.
void load_eeprom() {
    options = 0;
    last_sequence_no = 0;
    queue_tail = QUEUE_ENTRIES - 1;     // la próxima escritura irá a la 0

    if (!eeprom_ok) return;

    Epr_Data first, prev, cur, best;
    bool found = false;

    read_entry(0, first);
    prev = first;
    for (uint16_t i = 1; i <= QUEUE_ENTRIES; ++i) {
        if (i < QUEUE_ENTRIES) read_entry(i, cur);
        else cur = first;               // cierre de la cola circular

        if (entry_valid(prev)) {
            bool next_follows = entry_valid(cur) &&
                                cur.seq_no == (uint16_t)(prev.seq_no + 1);
            if (!next_follows) {
                // Candidato. Si hay varios (EEPROM dañada) nos quedamos con
                // el de secuencia más reciente.
                if (!found || (int16_t)(prev.seq_no - best.seq_no) > 0) {
                    best = prev;
                    queue_tail = i - 1;
                    found = true;
                }
            }
        }
        prev = cur;
    }

    if (found) {
        options = best.options;
        last_sequence_no = best.seq_no;
    }
}

void store_eeprom() {
    if (!eeprom_ok) return;
    queue_tail = (uint16_t)((queue_tail + 1) % QUEUE_ENTRIES);
    ++last_sequence_no;
    Epr_Data d;
    d.seq_no   = last_sequence_no;
    d.sig      = EPR_SIGNATURE;
    d.options  = options;
    d.spare[0] = d.spare[1] = d.spare[2] = 0;
    eeprom.put((uint32_t)queue_tail * EPR_PAGE_SIZE, d);
}

bool erase_eeprom() {
    options = 0;
    epr_data_dirty = false;
    if (!eeprom_ok) return false;

    uint8_t blank[EPR_PAGE_SIZE];
    memset(blank, 0xFF, sizeof(blank));
    for (uint16_t i = 0; i < QUEUE_ENTRIES; ++i) {
        eeprom.put((uint32_t)i * EPR_PAGE_SIZE, blank);
    }
    // Registro inicial con la firma y todo apagado.
    Epr_Data d;
    d.seq_no   = 0;
    d.sig      = EPR_SIGNATURE;
    d.options  = 0;
    d.spare[0] = d.spare[1] = d.spare[2] = 0;
    eeprom.put(0, d);
    queue_tail = 0;
    last_sequence_no = 0;
    return true;
}

/******************************************************************************
 * Salidas
 *****************************************************************************/

void set_port_power(uint8_t p, bool on) {
    if (on) state |= (uint8_t)(1u << p);
    else    state &= (uint8_t)~(1u << p);
    digitalWrite(power_pins[p], on ? HIGH : LOW);
    if (on) current_pwr[p] = 0.0f;  // se medirá en el próximo ciclo
}

void set_port_auto(uint8_t p, bool on) {
    uint8_t before = options;
    if (on) options |= (uint8_t)(1u << p);
    else    options &= (uint8_t)~(1u << p);
    if (options != before) epr_data_dirty = true;
}

void power_cycle() {
    digitalWrite(power_cycle_pin, HIGH);
    delay(POWER_CYCLE_PULSE_MS);
    digitalWrite(power_cycle_pin, LOW);
}

/******************************************************************************
 * Medidas
 *****************************************************************************/

float read_voltage() {
    voltage = analogRead(voltage_pin) * ADU2VOLTS;
    return voltage;
}

// Mide todos los canales y acumula amperios-hora con el tiempo real
// transcurrido desde la medida anterior.
void sample_currents(float dt_hours) {
    // Sin alimentación de 12 V no puede circular corriente por ninguna salida;
    // lo que leen los sensores es tensión que se cuela desde las entradas de
    // control. Se informa 0 y no se aprende desfase ni se acumulan Ah.
    if (read_voltage() < VIN_PRESENT_MIN) {
        for (uint8_t ch = 0; ch < NUM_CHANNELS; ++ch) current_pwr[ch] = 0.0f;
        return;
    }

    for (uint8_t ch = 0; ch < NUM_CHANNELS; ++ch) {
        float adu = (float)analogRead(current_pwr_pins[ch]);
        bool switchable = ch < NUM_SWITCHED;

        if (switchable && !(state & (1u << ch))) {
            // Puerto apagado: lo que se lee es el desfase de cero del sensor.
            float a = adu > OFFSET_MAX_ADU ? OFFSET_MAX_ADU : adu;
            if (!offset_known[ch]) {
                offset_adu[ch] = a;
                offset_known[ch] = true;
            } else {
                offset_adu[ch] += OFFSET_ALPHA * (a - offset_adu[ch]);
            }
            current_pwr[ch] = 0.0f;
            continue;
        }

        float net = adu - (switchable ? offset_adu[ch] : 0.0f);
        if (net < 0.0f) net = 0.0f;
        float amps = net * ADU2AMPS * calibration_mult_pwr[ch];
        if (amps < AMPS_NOISE_FLOOR) amps = 0.0f;
        current_pwr[ch] = amps;
        ah_pwr[ch] += (double)amps * dt_hours;
    }
}

float total_current() {
    float amps = 0.0f;
    for (uint8_t ch = 0; ch < NUM_CHANNELS; ++ch) {
        if (current_pwr[ch] >= AMPS_TOTAL_FLOOR) amps += current_pwr[ch];
    }
    return amps;
}

float total_ah() {
    double ah = 0.0;
    for (uint8_t ch = 0; ch < NUM_CHANNELS; ++ch) ah += ah_pwr[ch];
    return (float)ah;
}

void reset_totals() {
    for (uint8_t ch = 0; ch < NUM_CHANNELS; ++ch) ah_pwr[ch] = 0.0;
    run_seconds = 0;
}

/******************************************************************************
 * Análisis de comandos
 *****************************************************************************/

// Devuelve el canal (0..max_port) o -1 si no es válido. Tras el dígito solo
// puede venir el final de línea (lectura) o ':' (escritura).
static int parse_port(int max_port, bool needs_value) {
    if (cmd_len <= CMD_PORT) return -1;
    char d = cmd_buffer[CMD_PORT];
    if (d < '0' || d > '9') return -1;
    int p = d - '0';
    if (p > max_port) return -1;
    if (needs_value) {
        if (cmd_len <= CMD_VALUE || cmd_buffer[CMD_SEP] != ':') return -1;
    } else if (cmd_len != CMD_PORT + 1) {
        return -1;
    }
    return p;
}

static bool parse_bool(const char *v, bool &out) {
    if (!strcmp(v, "1") || !strcmp(v, "ON")  || !strcmp(v, "TRUE"))  { out = true;  return true; }
    if (!strcmp(v, "0") || !strcmp(v, "OFF") || !strcmp(v, "FALSE")) { out = false; return true; }
    return false;
}

static bool parse_float(const char *v, float &out) {
    char *end;
    double d = strtod(v, &end);
    if (end == v || *end != '\0') return false;
    out = (float)d;
    return true;
}

static bool is_cmd(const char *name) {
    return !strncmp(cmd_buffer, name, 3);
}

// Para comandos sin canal: "CCC?" o "CCC#" exactos.
static bool plain(char type) {
    return cmd_len == 4 && cmd_buffer[CMD_TYPE] == type;
}

static void cmd_switch_flag(bool is_auto) {
    char type = cmd_buffer[CMD_TYPE];
    if (type == '#') {
        int p = parse_port(NUM_SWITCHED - 1, true);
        bool v;
        if (p < 0 || !parse_bool(&cmd_buffer[CMD_VALUE], v)) { reply_err("port or val"); return; }
        if (is_auto) set_port_auto((uint8_t)p, v);
        else         set_port_power((uint8_t)p, v);
        reply_ok();
    } else if (type == '?') {
        int p = parse_port(NUM_SWITCHED - 1, false);
        if (p < 0) { reply_err("port"); return; }
        uint8_t bits = is_auto ? options : state;
        reply_text((bits & (1u << p)) ? "ON" : "OFF");
    } else {
        reply_err("cmd type");
    }
}

static void cmd_all() {
    char num[24];
    size_t n = 0;
    n += snprintf(rsp_buffer + n, sizeof(rsp_buffer) - n, "OK:%u,%u", state, options);
    for (uint8_t ch = 0; ch < NUM_CHANNELS && n < sizeof(rsp_buffer); ++ch) {
        n += snprintf(rsp_buffer + n, sizeof(rsp_buffer) - n, ",%s",
                      fmt_float(num, sizeof(num), current_pwr[ch], 3));
    }
    if (n < sizeof(rsp_buffer))
        n += snprintf(rsp_buffer + n, sizeof(rsp_buffer) - n, ",%s",
                      fmt_float(num, sizeof(num), voltage, 2));
    if (n < sizeof(rsp_buffer))
        n += snprintf(rsp_buffer + n, sizeof(rsp_buffer) - n, ",%s",
                      fmt_float(num, sizeof(num), InternalTemperature.readTemperatureC(), 2));
    if (n < sizeof(rsp_buffer))
        n += snprintf(rsp_buffer + n, sizeof(rsp_buffer) - n, ",%s",
                      fmt_float(num, sizeof(num), total_ah(), 3));
    if (n < sizeof(rsp_buffer))
        n += snprintf(rsp_buffer + n, sizeof(rsp_buffer) - n, ",%s",
                      fmt_float(num, sizeof(num), total_current(), 3));
    Serial.print(rsp_buffer);
    Serial.print('\n');
}

void parse_command() {
    if (cmd_len < 4) { reply_err("unknown cmd"); return; }

    // Comandos insensibles a mayúsculas/minúsculas.
    for (uint8_t i = 0; i < cmd_len; ++i) cmd_buffer[i] = (char)toupper((unsigned char)cmd_buffer[i]);

    char type = cmd_buffer[CMD_TYPE];
    int p;

    if (is_cmd("PWR")) {
        cmd_switch_flag(false);
    } else if (is_cmd("PWA")) {
        cmd_switch_flag(true);
    } else if (is_cmd("PWC")) {
        if (type != '?') { reply_err("cmd type"); return; }
        if ((p = parse_port(NUM_CHANNELS - 1, false)) < 0) { reply_err("port"); return; }
        reply_float(current_pwr[p], 3);
    } else if (is_cmd("PAH")) {
        if (type == '?') {
            if ((p = parse_port(NUM_CHANNELS - 1, false)) < 0) { reply_err("port"); return; }
            reply_float((float)ah_pwr[p], 2);
        } else if (type == '#') {
            float v;
            p = parse_port(NUM_CHANNELS - 1, true);
            if (p < 0 || !parse_float(&cmd_buffer[CMD_VALUE], v) || v < 0.0f) { reply_err("port or val"); return; }
            ah_pwr[p] = v;
            reply_ok();
        } else {
            reply_err("cmd type");
        }
    } else if (is_cmd("ADC")) {
        if (type != '?') { reply_err("cmd type"); return; }
        if ((p = parse_port(NUM_CHANNELS - 1, false)) < 0) { reply_err("port"); return; }
        int adu = analogRead(current_pwr_pins[p]);
        snprintf(rsp_buffer, sizeof(rsp_buffer), "OK:%04x %5d\n", adu, adu);
        Serial.print(rsp_buffer);
    } else if (is_cmd("VER")) {
        if (!plain('?')) { reply_err("cmd type"); return; }
        reply_text(FW_VERSION);
    } else if (is_cmd("CUR")) {
        if (!plain('?')) { reply_err("cmd type"); return; }
        reply_float(total_current(), 3);
    } else if (is_cmd("AHT")) {
        if (!plain('?')) { reply_err("cmd type"); return; }
        reply_float(total_ah(), 2);
    } else if (is_cmd("VIN")) {
        if (!plain('?')) { reply_err("cmd type"); return; }
        reply_float(read_voltage(), 2);
    } else if (is_cmd("TMP")) {
        if (!plain('?')) { reply_err("cmd type"); return; }
        reply_float(InternalTemperature.readTemperatureC(), 2);
    } else if (is_cmd("RNT")) {
        if (!plain('?')) { reply_err("cmd type"); return; }
        unsigned long h = run_seconds / 3600UL;
        unsigned int  m = (unsigned int)((run_seconds / 60UL) % 60UL);
        unsigned int  s = (unsigned int)(run_seconds % 60UL);
        snprintf(rsp_buffer, sizeof(rsp_buffer), "OK:%03lu:%02u:%02u\n", h, m, s);
        Serial.print(rsp_buffer);
    } else if (is_cmd("CLR")) {
        if (!plain('#')) { reply_err("cmd type"); return; }
        reset_totals();
        reply_ok();
    } else if (is_cmd("ERA")) {
        if (!plain('#')) { reply_err("cmd type"); return; }
        if (erase_eeprom()) reply_ok();
        else reply_err("eeprom");
    } else if (is_cmd("SPR")) {
        if (!plain('#')) { reply_err("cmd type"); return; }
        in_protection = true;
        watchdog_deadline = clock_seconds + WATCHDOG_TIMEOUT_S;
        reply_ok();
    } else if (is_cmd("EPR")) {
        if (!plain('#')) { reply_err("cmd type"); return; }
        in_protection = false;
        reply_ok();
    } else if (is_cmd("WDG")) {
        if (!plain('#')) { reply_err("cmd type"); return; }
        watchdog_deadline = clock_seconds + WATCHDOG_TIMEOUT_S;
        reply_ok();
    } else if (is_cmd("PCN")) {
        if (!plain('#')) { reply_err("cmd type"); return; }
        reply_ok();                 // se responde antes de cortar
        Serial.flush();
        power_cycle();
    } else if (is_cmd("ALL")) {
        if (!plain('?')) { reply_err("cmd type"); return; }
        cmd_all();
    } else {
        reply_err("unknown cmd");
    }
}

// Lee del puerto serie sin bloquear y procesa cada línea completa.
void poll_serial() {
    while (Serial.available() > 0) {
        int c = Serial.read();
        if (c < 0) break;
        if (c == '\r') continue;
        if (c == '\n') {
            if (cmd_overflow) {
                reply_err("too long");
            } else if (cmd_len > 0) {
                cmd_buffer[cmd_len] = '\0';
                parse_command();
            }
            cmd_len = 0;
            cmd_overflow = false;
            continue;
        }
        if (cmd_len < CMD_BUFFER_SIZE - 1) cmd_buffer[cmd_len++] = (char)c;
        else cmd_overflow = true;
    }
}

/******************************************************************************
 * setup / loop
 *****************************************************************************/

void setup() {
    // Lo primero: la línea de reinicio del Pi en reposo.
    pinMode(power_cycle_pin, OUTPUT);
    digitalWrite(power_cycle_pin, LOW);

    Serial.begin(230400);           // por USB la velocidad se ignora

    for (uint8_t ch = 0; ch < NUM_CHANNELS; ++ch) {
        current_pwr[ch] = 0.0f;
        offset_adu[ch] = 0.0f;
        offset_known[ch] = false;
        ah_pwr[ch] = 0.0;
    }

    Wire.setSDA(i2c_sda_pin);
    Wire.setSCL(i2c_scl_pin);
    Wire.begin();
    Wire.setClock(400000);

    eeprom_ok = eeprom.begin();
    if (eeprom_ok) eeprom.setMemorySize(EEPROM_SIZE);
    load_eeprom();

    // Estado inicial de las salidas según el arranque automático.
    for (uint8_t p = 0; p < NUM_SWITCHED; ++p) {
        pinMode(power_pins[p], OUTPUT);
        set_port_power(p, (options & (1u << p)) != 0);
    }

    analogReference(EXTERNAL);
    analogReadResolution(12);
    analogReadAveraging(ADC_AVERAGING);

    uint32_t now = millis();
    last_amp_ms = last_epr_ms = last_clock_ms = now;
    sample_currents(0.0f);
}

void loop() {
    poll_serial();

    uint32_t now = millis();

    // Medidas de corriente.
    if ((uint32_t)(now - last_amp_ms) >= AMP_PERIOD_MS) {
        float dt_hours = (float)(now - last_amp_ms) / 3600000.0f;
        last_amp_ms = now;
        sample_currents(dt_hours);
    }

    // Guardado diferido en EEPROM.
    if ((uint32_t)(now - last_epr_ms) >= EPR_PERIOD_MS) {
        last_epr_ms = now;
        if (epr_data_dirty) {
            store_eeprom();
            epr_data_dirty = false;
        }
    }

    // Reloj de segundos y watchdog (sin deriva acumulada).
    while ((uint32_t)(now - last_clock_ms) >= CLOCK_PERIOD_MS) {
        last_clock_ms += CLOCK_PERIOD_MS;
        ++clock_seconds;
        ++run_seconds;
        if (in_protection && (int32_t)(clock_seconds - watchdog_deadline) > 0) {
            power_cycle();
            in_protection = false;
        }
    }
}
