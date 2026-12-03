// smart_wait_buzzer.ino - the ESP32 that beeps when a Smart Wait alert fires.
// Same wiring and commands as before (relay on pin 6, buzzer on pin 5), plus a VOLUME setting.
// The buzzer starts at 1% volume, and can go far below that (0.02%) for a quiet hackathon room.
//
// Commands over USB serial (115200 baud), sent by esp32_alert.py:
//   V<volume> set buzzer volume in percent, decimals allowed: "V1", "V0.5", "V0.05", "V40"   (default 1)
//   R0 / R1   relay stays still during alerts (quiet, default) / relay switches with the buzzer
//   1         buzzer ON (+ relay if R1)  0  buzzer + relay OFF
//   2         buzzer ON for 3 seconds, then OFF (the Smart Wait alert) (+ relay if R1)
// The relay is a mechanical switch: its click cannot be made quieter, only skipped (R0).
//
// How the volume works: the buzzer pin is switched on and off very fast (PWM) and is only "on" for
// VOLUME percent of the time, so the buzzer gets that share of the power. No extra parts needed.
// 12-bit PWM (4096 steps) gives levels down to 1/4096 = about 0.02%.

const int RELAY_PIN = 6;      // active-low relay: LOW = ON
const int BUZZER_PIN = 5;
const int PWM_BITS = 12;
const long PWM_MAX = 4095;
long volumeHundredths = 100;  // volume in hundredths of a percent: 100 = 1% (start quiet)
bool relayEnabled = false;    // no click unless asked for (R1), e.g. once the USB lamp is wired to it

void relayOn()  { if (relayEnabled) digitalWrite(RELAY_PIN, LOW); }
void relayOff() { digitalWrite(RELAY_PIN, HIGH); }

void buzzerOn() {
  long duty = volumeHundredths * PWM_MAX / 10000;
  if (volumeHundredths > 0 && duty < 1) duty = 1;   // any volume above 0 still makes some sound
  analogWrite(BUZZER_PIN, duty);
}

void buzzerOff() {
  analogWrite(BUZZER_PIN, 0);
  digitalWrite(BUZZER_PIN, LOW);
}

// Reads a number like "25", "0.5" or "0.05" after "V" and returns it in hundredths of a percent.
// Waits up to 200 ms for the characters; stops at the newline. Nothing readable = keep the old volume.
long readVolume() {
  long whole = 0, decimals = 0;
  int decimalDigits = 0;
  bool gotDigit = false, afterDot = false;
  unsigned long start = millis();
  while (millis() - start < 200) {
    int c = Serial.read();              // -1 = nothing yet
    if (c < 0) continue;
    start = millis();
    if (c == '.' && !afterDot) { afterDot = true; continue; }
    if (c < '0' || c > '9') break;      // the newline ends the number
    gotDigit = true;
    if (!afterDot) {
      if (whole < 1000) whole = whole * 10 + (c - '0');
    } else if (decimalDigits < 2) {
      decimals = decimals * 10 + (c - '0');
      decimalDigits++;
    }
  }
  if (!gotDigit) return volumeHundredths;
  if (decimalDigits == 1) decimals *= 10;  // "0.5" = 50 hundredths
  return whole * 100 + decimals;
}

void printVolume() {
  Serial.print("Volume: ");
  Serial.print(volumeHundredths / 100);
  Serial.print(".");
  if (volumeHundredths % 100 < 10) Serial.print("0");
  Serial.print(volumeHundredths % 100);
  Serial.print("% (pulse ");
  long duty = volumeHundredths * PWM_MAX / 10000;
  if (volumeHundredths > 0 && duty < 1) duty = 1;
  Serial.print(duty);
  Serial.println("/4095)");
}

void setup() {
  Serial.begin(115200);
  pinMode(RELAY_PIN, OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);
  analogWriteResolution(BUZZER_PIN, PWM_BITS);
  digitalWrite(RELAY_PIN, HIGH);   // Relay OFF (active-low)
  buzzerOff();
  Serial.println("Ready: V<volume %> R<0|1 relay> 1 = ON, 0 = OFF, 2 = 3s Pulse");
}

void loop() {
  if (Serial.available() > 0) {
    char command = Serial.read();

    if (command == 'V' || command == 'v') {
      // Read ONCE into a variable: constrain() is a macro that would call readVolume() up to 3 times
      long wanted = readVolume();
      volumeHundredths = constrain(wanted, 0L, 10000L);
      printVolume();
    } else if (command == 'R' || command == 'r') {
      unsigned long start = millis();
      int c = -1;
      while (c < 0 && millis() - start < 200) c = Serial.read();
      relayEnabled = (c == '1');
      if (!relayEnabled) relayOff();
      Serial.println(relayEnabled ? "Relay: used during alerts" : "Relay: stays off (quiet)");
    } else if (command == '1') {
      relayOn();
      buzzerOn();
      Serial.println("Status: ON");
    } else if (command == '0') {
      relayOff();
      buzzerOff();
      Serial.println("Status: OFF");
    } else if (command == '2') {
      relayOn();
      buzzerOn();
      Serial.println("Status: 3s Pulse ON");
      delay(3000);
      relayOff();
      buzzerOff();
      Serial.println("Status: Pulse Complete (OFF)");
    }
  }
}
