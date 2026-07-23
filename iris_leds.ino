/*
  ============================================================================
  iris_leds.ino
  ============================================================================
  Firmware para el proyecto "Iris": recibe comandos de luz por serial desde
  iris-bridge.py y los traduce a 3 LEDs RGB de ANODO COMUN (9 canales en
  total), usando PWM POR SOFTWARE con resolucion completa de 0 a 255 por
  canal (Arduino Uno solo, sin drivers ni modulos externos).

      IrisAI: Nonverbal communication experiment with a small language model
    Copyright (C) 2026  Sergio Ruiz

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with this program.  If not, see <https://www.gnu.org/licenses/>.
  ============================================================================
*/

#include <Arduino.h>
#include <math.h>

const uint8_t NUM_CHANNELS = 9;
const uint8_t CHANNEL_PINS[NUM_CHANNELS] = {2, 3, 4, 5, 6, 7, 8, 9, 10};

// TIPOS
struct RGB {
  uint8_t r, g, b;
};

enum EffectType {
  EFFECT_SOLID,
  EFFECT_FADE,
  EFFECT_PULSE,
  EFFECT_BREATHE,
  EFFECT_BLINK,
  EFFECT_RAINBOW
};

volatile uint8_t *channelPort[NUM_CHANNELS];
uint8_t channelMask[NUM_CHANNELS];
uint8_t brightness[NUM_CHANNELS];
uint8_t pwmCounter = 0;

void softPWMSetup() {
  for (uint8_t i = 0; i < NUM_CHANNELS; i++) {
    pinMode(CHANNEL_PINS[i], OUTPUT);
    channelPort[i] = portOutputRegister(digitalPinToPort(CHANNEL_PINS[i]));
    channelMask[i] = digitalPinToBitMask(CHANNEL_PINS[i]);
    brightness[i] = 0;
    *channelPort[i] |= channelMask[i];
  }
}

void softPWMTick() {
  pwmCounter++;
  for (uint8_t i = 0; i < NUM_CHANNELS; i++) {
    if (pwmCounter < brightness[i]) {
      *channelPort[i] &= ~channelMask[i];  // LOW -> encendido
    } else {
      *channelPort[i] |= channelMask[i];   // HIGH -> apagado
    }
  }
}


// ESTADO DE COLOR / EFECTO ACTUAL
RGB targetColor[3];
RGB currentColor[3];
RGB fadeFromColor[3];

EffectType currentEffect = EFFECT_SOLID;
uint16_t effectSpeedMs = 450;
uint8_t effectParam = 0;
unsigned long effectStartMs = 0;


// TIMEOUT DE INACTIVIDAD
const unsigned long IDLE_TIMEOUT_MS = 20000UL;
const RGB IDLE_COLOR = {15, 15, 25};
const uint16_t IDLE_SPEED_MS = 900;

unsigned long lastCommandMs = 0;
bool idleApplied = false;
bool idleTimeoutEnabled = true;


// UTILIDADES DE COLOR
uint8_t lerp8(uint8_t a, uint8_t b, float t) {
  if (t < 0) t = 0;
  if (t > 1) t = 1;
  return (uint8_t)(a + ((float)b - (float)a) * t);
}

RGB scaleRGB(const RGB &c, float level) {
  if (level < 0) level = 0;
  if (level > 1) level = 1;
  RGB out;
  out.r = (uint8_t)(c.r * level);
  out.g = (uint8_t)(c.g * level);
  out.b = (uint8_t)(c.b * level);
  return out;
}

RGB hsvToRgb(float h, float s, float v) {
  h = fmod(h, 360.0);
  if (h < 0) h += 360.0;
  float c = v * s;
  float x = c * (1.0 - fabs(fmod(h / 60.0, 2.0) - 1.0));
  float m = v - c;
  float r, g, b;
  if (h < 60)       { r = c; g = x; b = 0; }
  else if (h < 120)  { r = x; g = c; b = 0; }
  else if (h < 180)  { r = 0; g = c; b = x; }
  else if (h < 240)  { r = 0; g = x; b = c; }
  else if (h < 300)  { r = x; g = 0; b = c; }
  else               { r = c; g = 0; b = x; }
  RGB out;
  out.r = (uint8_t)((r + m) * 255.0);
  out.g = (uint8_t)((g + m) * 255.0);
  out.b = (uint8_t)((b + m) * 255.0);
  return out;
}

// ACTUALIZACION DE EFECTOS (no bloqueante, basada en millis())
void updateEffect() {
  unsigned long elapsed = millis() - effectStartMs;
  uint16_t dur = effectSpeedMs;
  if (dur == 0) dur = 1;

  switch (currentEffect) {

    case EFFECT_SOLID: {
      for (uint8_t i = 0; i < 3; i++) currentColor[i] = targetColor[i];
      break;
    }

    case EFFECT_FADE: {
      float t = (float)elapsed / (float)dur;
      if (t > 1.0) t = 1.0;
      for (uint8_t i = 0; i < 3; i++) {
        currentColor[i].r = lerp8(fadeFromColor[i].r, targetColor[i].r, t);
        currentColor[i].g = lerp8(fadeFromColor[i].g, targetColor[i].g, t);
        currentColor[i].b = lerp8(fadeFromColor[i].b, targetColor[i].b, t);
      }
      break;
    }

    case EFFECT_PULSE: {
      unsigned long cycle = (unsigned long)dur * 2;
      float level;
      if (elapsed >= cycle) {
        level = 1.0;
      } else if (elapsed < dur) {
        level = (float)elapsed / (float)dur;
      } else {
        level = 1.0 - (float)(elapsed - dur) / (float)dur;
      }
      for (uint8_t i = 0; i < 3; i++) currentColor[i] = scaleRGB(targetColor[i], level);
      break;
    }

    case EFFECT_BREATHE: {
      unsigned long cycle = (unsigned long)dur * 2;
      unsigned long t = elapsed % cycle;
      float level = (t < dur) ? (float)t / (float)dur
                               : 1.0 - (float)(t - dur) / (float)dur;
      level = level * level;
      for (uint8_t i = 0; i < 3; i++) currentColor[i] = scaleRGB(targetColor[i], level);
      break;
    }

    case EFFECT_BLINK: {
      uint16_t totalToggles = (uint16_t)effectParam * 2;
      if (totalToggles == 0) totalToggles = 2;
      unsigned long slot = elapsed / dur;
      bool ledOn = (slot >= totalToggles) ? true : (slot % 2 == 0);
      RGB off = {0, 0, 0};
      for (uint8_t i = 0; i < 3; i++) currentColor[i] = ledOn ? targetColor[i] : off;
      break;
    }

    case EFFECT_RAINBOW: {
      unsigned long cyclePeriod = (unsigned long)dur * 60UL;
      if (cyclePeriod == 0) cyclePeriod = 1;
      for (uint8_t i = 0; i < 3; i++) {
        float phase = fmod((float)elapsed / (float)cyclePeriod + (i / 3.0), 1.0);
        currentColor[i] = hsvToRgb(phase * 360.0, 1.0, 1.0);
      }
      break;
    }
  }
}

void applyColorsToPWM() {
  brightness[0] = currentColor[0].r;
  brightness[1] = currentColor[0].g;
  brightness[2] = currentColor[0].b;
  brightness[3] = currentColor[1].r;
  brightness[4] = currentColor[1].g;
  brightness[5] = currentColor[1].b;
  brightness[6] = currentColor[2].r;
  brightness[7] = currentColor[2].g;
  brightness[8] = currentColor[2].b;
}


// PARSEO DEL PROTOCOLO SERIAL
const uint8_t LINE_BUFFER_SIZE = 96;
char lineBuffer[LINE_BUFFER_SIZE];
uint8_t lineLen = 0;

EffectType parseEffectName(const char *name) {
  if (strcmp(name, "SOLID") == 0)   return EFFECT_SOLID;
  if (strcmp(name, "FADE") == 0)    return EFFECT_FADE;
  if (strcmp(name, "PULSE") == 0)   return EFFECT_PULSE;
  if (strcmp(name, "BREATHE") == 0) return EFFECT_BREATHE;
  if (strcmp(name, "BLINK") == 0)   return EFFECT_BLINK;
  if (strcmp(name, "RAINBOW") == 0) return EFFECT_RAINBOW;
  return EFFECT_SOLID;
}

bool parseRGBToken(char *token, RGB &out) {
  char *sub = token;
  char *rTok = strtok_r(sub, ",", &sub);
  char *gTok = strtok_r(NULL, ",", &sub);
  char *bTok = strtok_r(NULL, ",", &sub);
  if (rTok == NULL || gTok == NULL || bTok == NULL) return false;
  out.r = (uint8_t)constrain(atoi(rTok), 0, 255);
  out.g = (uint8_t)constrain(atoi(gTok), 0, 255);
  out.b = (uint8_t)constrain(atoi(bTok), 0, 255);
  return true;
}

void parseCommand(char *line) {
  char *rest = line;

  char *tok = strtok_r(rest, "|", &rest);
  if (tok == NULL) return;
  bool isHold;
  if (strcmp(tok, "CMD") == 0) {
    isHold = false;
  } else if (strcmp(tok, "HOLD") == 0) {
    isHold = true;
  } else {
    return;
  }

  tok = strtok_r(NULL, "|", &rest);
  if (tok == NULL) return;
  EffectType newEffect = parseEffectName(tok);

  tok = strtok_r(NULL, "|", &rest);
  if (tok == NULL) return;
  uint16_t newSpeed = (uint16_t)atoi(tok);
  if (newSpeed == 0) newSpeed = 1;

  tok = strtok_r(NULL, "|", &rest);
  if (tok == NULL) return;
  uint8_t newParam = (uint8_t)atoi(tok);

  RGB newColors[3];
  for (uint8_t i = 0; i < 3; i++) {
    tok = strtok_r(NULL, "|", &rest);
    if (tok == NULL) return;
    if (!parseRGBToken(tok, newColors[i])) return;
  }


  for (uint8_t i = 0; i < 3; i++) {
    fadeFromColor[i] = currentColor[i];
    targetColor[i] = newColors[i];
  }
  currentEffect = newEffect;
  effectSpeedMs = newSpeed;
  effectParam = newParam;
  effectStartMs = millis();

  lastCommandMs = effectStartMs;

  if (isHold) {
    idleTimeoutEnabled = false;
  } else {
    idleTimeoutEnabled = true;
    idleApplied = false;
  }
}

void readSerialCommand() {
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\n') {
      lineBuffer[lineLen] = '\0';
      if (lineLen > 0) parseCommand(lineBuffer);
      lineLen = 0;
    } else if (c != '\r') {
      if (lineLen < LINE_BUFFER_SIZE - 1) {
        lineBuffer[lineLen++] = c;
      } else {
        lineLen = 0;
      }
    }
  }
}


void applyIdleGesture() {
  for (uint8_t i = 0; i < 3; i++) {
    fadeFromColor[i] = currentColor[i];
    targetColor[i] = IDLE_COLOR;
  }
  currentEffect = EFFECT_BREATHE;
  effectSpeedMs = IDLE_SPEED_MS;
  effectParam = 0;
  effectStartMs = millis();
  idleApplied = true;
}


void setup() {
  Serial.begin(9600);
  softPWMSetup();

  RGB off = {0, 0, 0};
  for (uint8_t i = 0; i < 3; i++) {
    targetColor[i] = off;
    currentColor[i] = off;
    fadeFromColor[i] = off;
  }
  currentEffect = EFFECT_SOLID;
  effectSpeedMs = 450;
  effectStartMs = millis();
  lastCommandMs = effectStartMs;
}

const uint8_t EFFECT_UPDATE_INTERVAL_MS = 2;
unsigned long lastEffectUpdateMs = 0;

void loop() {
  readSerialCommand();

  unsigned long now = millis();

  if (idleTimeoutEnabled && !idleApplied && (now - lastCommandMs >= IDLE_TIMEOUT_MS)) {
    applyIdleGesture();
  }

  if (now - lastEffectUpdateMs >= EFFECT_UPDATE_INTERVAL_MS) {
    updateEffect();
    applyColorsToPWM();
    lastEffectUpdateMs = now;
  }

  softPWMTick();
}
