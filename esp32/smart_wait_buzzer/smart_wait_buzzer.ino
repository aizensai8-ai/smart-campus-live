// smart_wait_buzzer.ino - the ESP32 that beeps when a Smart Wait alert fires.
// Same wiring and commands as before (relay on pin 6, buzzer on pin 5), plus a VOLUME setting.
// The buzzer now starts at 1% volume, so it is barely audible in a quiet hackathon room.
//
// Commands over USB serial (115200 baud), sent by esp32_alert.py:
//   V<0-100>  set buzzer volume in percent, e.g. "V1" or "V40"   (default 1)
//   1         relay + buzzer ON          0  relay + buzzer OFF
//   2         relay + buzzer ON for 3 seconds, then OFF (the Smart Wait alert)
//
// How the volume works: the buzzer pin is switched on and off very fast (PWM) and is only "on" for
// VOLUME percent of the time, so the buzzer gets that share of the power. No extra parts needed.

const int RELAY_PIN = 6;      // active-low relay: LOW = ON
const int BUZZER_PIN = 5;
int volumePercent = 1;        // start quiet

void buzzerOn() {
  // 0-255 PWM. Volume 1 is the quietest possible pulse; any volume above 0 still makes some sound
  int duty = map(constrain(volumePercent, 0, 100), 0, 100, 0, 255);
  if (volumePercent == 1) duty = 1;   // "1%" = the smallest pulse the chip can make (1/255, about 0.4% power): quietest possible
  analogWrite(BUZZER_PIN, duty);
}

void buzzerOff() {
  analogWrite(BUZZER_PIN, 0);
  digitalWrite(BUZZER_PIN, LOW);
}

// Reads the digits after "V" one by one. Waits up to 200 ms for them; stops at the first non-digit
// (the newline). No digits = keep the old volume.
int readNumber() {
  int value = 0;
  bool gotDigit = false;
  unsigned long start = millis();
  while (millis() - start < 200) {
    int c = Serial.read();              // -1 = nothing yet
    if (c < 0) continue;
    if (c < '0' || c > '9') break;      // the newline ends the number
    value = value * 10 + (c - '0');
    gotDigit = true;
    if (value > 100) value = 100;
    start = millis();
  }
  return gotDigit ? value : volumePercent;
}

void setup() {
  Serial.begin(115200);

  pinMode(RELAY_PIN, OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);
  digitalWrite(RELAY_PIN, HIGH);   // Relay OFF (active-low)
  buzzerOff();
  Serial.println("Ready: V<0-100> = volume %, 1 = ON, 0 = OFF, 2 = 3s Pulse");
}

void loop() {
  if (Serial.available() > 0) {
    char command = Serial.read();

    if (command == 'V' || command == 'v') {
      // Read ONCE into a variable: constrain() is a macro that would call readNumber() up to 3 times
      int wanted = readNumber();
      volumePercent = constrain(wanted, 0, 100);
      Serial.print("Volume: ");
      Serial.print(volumePercent);
      Serial.println("%");
    } else if (command == '1') {
      digitalWrite(RELAY_PIN, LOW);
      buzzerOn();
      Serial.println("Status: ON");
    } else if (command == '0') {
      digitalWrite(RELAY_PIN, HIGH);
      buzzerOff();
      Serial.println("Status: OFF");
    } else if (command == '2') {
      digitalWrite(RELAY_PIN, LOW);
      buzzerOn();
      Serial.println("Status: 3s Pulse ON");
      delay(3000);
      digitalWrite(RELAY_PIN, HIGH);
      buzzerOff();
      Serial.println("Status: Pulse Complete (OFF)");
    }
  }
}
