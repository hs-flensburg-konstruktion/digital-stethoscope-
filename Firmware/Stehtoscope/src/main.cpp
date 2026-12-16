#include <WiFi.h>
#include <ESPAsyncWebServer.h>
#include <SPI.h>
#include <SD.h>

// ---- Mikrofon-Frontend auswaehlen --------------------------------------
// Genau EINE der beiden Zeilen aktiv lassen, die andere auskommentieren.
// Der restliche Code (WLAN, SD-Aufnahme, Webserver) bleibt in beiden
// Faellen unveraendert - nur readAudioBlock() und die Init in setup()
// unterscheiden sich.
// #define MIC_PIEZO
#define MIC_PDM

#if defined(MIC_PIEZO) && defined(MIC_PDM)
  #error "Nur MIC_PIEZO oder MIC_PDM aktivieren, nicht beide."
#elif !defined(MIC_PIEZO) && !defined(MIC_PDM)
  #error "Ein Mikrofon-Frontend auswaehlen: MIC_PIEZO oder MIC_PDM."
#endif

#if defined(MIC_PIEZO)
// Piezo-Kontaktmikrofon + OpAmp-Verstaerker + RC-Tiefpass -> analoger Eingang.
// GPIO1 = ADC1_CHANNEL_0 auf dem ESP32-S3. ADC1 ist Pflicht: ADC2 teilt sich
// Hardware mit dem WLAN-Radio und liefert waehrend aktivem WLAN keine
// brauchbaren Werte mehr.
const uint8_t PIEZO_PIN = 1;
const uint32_t SAMPLE_RATE = 12000;
#elif defined(MIC_PDM)
#include <ESP_I2S.h>
// SPK0641HT4H -> ESP32-S3-Zero, siehe CLAUDE.md Verkabelungstabelle
const uint8_t PDM_CLK  = 1;   // GP1 -> Mic CLK
const uint8_t PDM_DATA = 2;   // GP2 -> Mic DATA
const uint32_t SAMPLE_RATE = 8000;
I2SClass I2S;
#endif

const char *AP_SSID = "Stethoskop6";
const char *AP_PASSWORD = "stethoskop123";  // min. 8 Zeichen fuer WPA2

// SD-Modul (FSPI Default-Pins des ESP32-S3)
const uint8_t SD_CS   = 13;
const uint8_t SD_MOSI = 12;
const uint8_t SD_CLK  = 11;
const uint8_t SD_MISO = 10;

// Aufnahmen laufen direkt auf die SD-Karte (nicht mehr in den PSRAM-Puffer),
// dadurch ist die Dauer nicht mehr durch die knappen 2 MB PSRAM begrenzt.
// Deckel bei 2 Minuten ist eine bewusste Grenze, keine Hardware-Notwendigkeit.
const uint32_t RECORD_MAX_SECONDS = 120;
const size_t RECORD_MAX_SAMPLES = SAMPLE_RATE * RECORD_MAX_SECONDS;

AsyncWebServer server(80);
AsyncWebSocket ws("/ws");

bool sdReady = false;
SemaphoreHandle_t sdMutex;

File recordFile;
volatile bool recording = false;
volatile uint32_t recordSamples = 0;   // Samples in der aktuell offenen Datei
String currentRecordName = "";

static const char INDEX_HTML[] PROGMEM = R"HTML(
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Stethoscope</title>
<style>
  body { font-family: sans-serif; background:#111; color:#eee; margin:0; padding:1rem; }
  h1 { font-size: 1.2rem; }
  h2 { font-size: 1rem; color:#ccc; margin-top:1.5rem; }
  canvas { width:100%; height:220px; background:#000; border-radius:8px; display:block; }
  .controls { display:flex; gap:0.6rem; margin:1rem 0; flex-wrap:wrap; }
  button { flex:1; min-width:120px; padding:0.8rem; font-size:1rem; border:none; border-radius:8px; cursor:pointer; }
  #startBtn { background:#2e7d32; color:#fff; }
  #stopBtn  { background:#c62828; color:#fff; }
  button:disabled { background:#444; color:#888; pointer-events:none; }
  #status { margin-top:0.5rem; color:#aaa; }
  #dot { display:inline-block; width:10px; height:10px; border-radius:50%; background:#555; margin-right:6px; }
  #dot.live { background:#c62828; }
  ul#recList { list-style:none; padding:0; margin:0.5rem 0; }
  ul#recList li { display:flex; align-items:center; justify-content:space-between; gap:0.5rem; padding:0.5rem 0; border-bottom:1px solid #333; }
  ul#recList a { color:#4caf50; text-decoration:none; }
  ul#recList a:hover { text-decoration:underline; }
  .delBtn { flex:none; min-width:auto; padding:0.4rem 0.7rem; font-size:0.85rem; background:#333; color:#f28b82; }
  .delBtn:hover { background:#c62828; color:#fff; }
</style>
</head>
<body>
  <h1>DIY Stethoscope</h1>
  <canvas id="scope" width="800" height="220"></canvas>
  <div class="controls">
    <button id="startBtn" onclick="startRec()">Start recording</button>
    <button id="stopBtn" onclick="stopRec()" disabled>Stop recording</button>
  </div>
  <div id="status"><span id="dot"></span><span id="statusText">Connecting...</span></div>

  <h2>Recordings on SD card</h2>
  <ul id="recList"><li>Loading...</li></ul>

<script>
const canvas = document.getElementById('scope');
const ctx = canvas.getContext('2d');
let ring = new Int16Array(canvas.width);
let ringPos = 0;

function draw() {
  ctx.fillStyle = '#000';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.strokeStyle = '#4caf50';
  ctx.beginPath();
  const mid = canvas.height / 2;
  const scale = canvas.height / 2 / 4000; // +-4000 counts fill the height
  for (let x = 0; x < ring.length; x++) {
    const v = ring[(ringPos + x) % ring.length];
    const y = mid - v * scale;
    if (x === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  }
  ctx.stroke();
  requestAnimationFrame(draw);
}
requestAnimationFrame(draw);

let ws;
function connectWs() {
  ws = new WebSocket('ws://' + location.host + '/ws');
  ws.binaryType = 'arraybuffer';
  ws.onopen = () => { document.getElementById('dot').classList.add('live'); document.getElementById('statusText').textContent = 'Connected'; };
  ws.onclose = () => { document.getElementById('dot').classList.remove('live'); document.getElementById('statusText').textContent = 'Disconnected - reconnecting...'; setTimeout(connectWs, 1000); };
  ws.onmessage = (evt) => {
    const samples = new Int16Array(evt.data);
    for (let i = 0; i < samples.length; i++) {
      ring[ringPos] = samples[i];
      ringPos = (ringPos + 1) % ring.length;
    }
  };
}
connectWs();

function startRec() {
  fetch('/start').then(() => { refreshStatus(); refreshList(); });
}
function stopRec() {
  fetch('/stop').then(() => { refreshStatus(); refreshList(); });
}
function deleteRec(name) {
  if (!confirm('Delete "' + name + '"? This cannot be undone.')) return;
  fetch('/delete?file=' + encodeURIComponent(name)).then(() => { refreshList(); });
}

function fmtTime(sec) {
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return m + ':' + String(s).padStart(2, '0');
}

function refreshStatus() {
  fetch('/status').then(r => r.json()).then(st => {
    document.getElementById('startBtn').disabled = st.recording || !st.sdReady;
    document.getElementById('stopBtn').disabled = !st.recording;
    let txt;
    if (!st.sdReady) txt = 'No SD card found - recording not available';
    else if (st.recording) txt = 'Recording (' + st.file + '): ' + fmtTime(st.seconds) + ' / ' + fmtTime(st.maxSeconds);
    else txt = 'Ready.';
    document.getElementById('statusText').textContent = txt;
  });
}
setInterval(refreshStatus, 1000);
refreshStatus();

function refreshList() {
  fetch('/list').then(r => r.json()).then(files => {
    const ul = document.getElementById('recList');
    ul.innerHTML = '';
    if (files.length === 0) {
      ul.innerHTML = '<li>No recordings yet</li>';
      return;
    }
    files.slice().reverse().forEach(f => {
      const li = document.createElement('li');
      const a = document.createElement('a');
      a.href = '/download?file=' + encodeURIComponent(f.name);
      const seconds = f.bytes / (SAMPLE_RATE_JS * 2);
      a.textContent = f.name + ' (' + fmtTime(seconds) + ')';
      const del = document.createElement('button');
      del.className = 'delBtn';
      del.textContent = 'Delete';
      del.onclick = () => deleteRec(f.name);
      li.appendChild(a);
      li.appendChild(del);
      ul.appendChild(li);
    });
  });
}
const SAMPLE_RATE_JS = 8000;
setInterval(refreshList, 4000);
refreshList();
</script>
</body>
</html>
)HTML";

void writeWavHeader(uint8_t *hdr, uint32_t numSamples) {
  uint32_t dataBytes = numSamples * sizeof(int16_t);
  uint32_t byteRate = SAMPLE_RATE * sizeof(int16_t);

  memcpy(hdr, "RIFF", 4);
  uint32_t riffSize = 36 + dataBytes;
  memcpy(hdr + 4, &riffSize, 4);
  memcpy(hdr + 8, "WAVE", 4);
  memcpy(hdr + 12, "fmt ", 4);
  uint32_t fmtSize = 16;
  memcpy(hdr + 16, &fmtSize, 4);
  uint16_t audioFormat = 1;  // PCM
  memcpy(hdr + 20, &audioFormat, 2);
  uint16_t numChannels = 1;
  memcpy(hdr + 22, &numChannels, 2);
  memcpy(hdr + 24, &SAMPLE_RATE, 4);
  memcpy(hdr + 28, &byteRate, 4);
  uint16_t blockAlign = sizeof(int16_t);
  memcpy(hdr + 32, &blockAlign, 2);
  uint16_t bitsPerSample = 16;
  memcpy(hdr + 34, &bitsPerSample, 2);
  memcpy(hdr + 36, "data", 4);
  memcpy(hdr + 40, &dataBytes, 4);
}

// Naechster freier Dateiname "/rec0001.wav", "/rec0002.wav", ...
String naechsterDateiname() {
  for (int i = 1; i <= 9999; i++) {
    char name[24];
    snprintf(name, sizeof(name), "/rec%04d.wav", i);
    if (!SD.exists(name)) return String(name);
  }
  return "/rec9999.wav";  // Notfall: alle Slots belegt, letzte Datei ueberschreiben
}

// Muss innerhalb von sdMutex aufgerufen werden.
void schliesseAufnahmeIntern() {
  uint8_t hdr[44];
  writeWavHeader(hdr, recordSamples);
  recordFile.seek(0);
  recordFile.write(hdr, 44);
  recordFile.close();
  recording = false;
}

#if defined(MIC_PIEZO)
// Fester Zeittakt per esp_timer, da analogRead() selbst nicht getaktet ist
// (anders als I2S, das den Mikrofontakt hardwareseitig erzeugt).
const int64_t SAMPLE_PERIOD_US = 1000000LL / SAMPLE_RATE;

size_t readAudioBlock(int16_t *buf, size_t maxSamples) {
  static int64_t nextSampleTime = 0;
  static int rawMin = 4095, rawMax = 0;
  static uint32_t lastReport = 0;
  if (nextSampleTime == 0) nextSampleTime = esp_timer_get_time();

  for (size_t i = 0; i < maxSamples; i++) {
    while (esp_timer_get_time() < nextSampleTime) {
      // busy warten bis zum naechsten Sample-Zeitpunkt
    }
    nextSampleTime += SAMPLE_PERIOD_US;

    int raw = analogRead(PIEZO_PIN);  // 0..4095 (12 bit)
    if (raw < rawMin) rawMin = raw;
    if (raw > rawMax) rawMax = raw;
    buf[i] = (int16_t)raw - 2048;     // um Ruhepegel (OpAmp-Arbeitspunkt) zentrieren
  }

  // Verifikations-Ausgabe: 1x/Sekunde pruefen, ob der Ruhepegel bei ~2048 liegt.
  // Deutliche Abweichung -> Spannungsteiler/OpAmp-Arbeitspunkt falsch eingestellt,
  // das sieht man hier sofort statt spaeter in einer stillen WAV-Datei.
  uint32_t now = millis();
  if (now - lastReport >= 1000) {
    Serial.printf("[Piezo-ADC] raw min=%d max=%d (Ruhepegel-Ziel: ~2048)\n", rawMin, rawMax);
    rawMin = 4095;
    rawMax = 0;
    lastReport = now;
  }

  return maxSamples;
}
#elif defined(MIC_PDM)
size_t readAudioBlock(int16_t *buf, size_t maxSamples) {
  size_t bytes = I2S.readBytes((char *)buf, maxSamples * sizeof(int16_t));
  return bytes / sizeof(int16_t);
}
#endif

void audioTask(void *arg) {
  int16_t buf[256];
  for (;;) {
    size_t n = readAudioBlock(buf, 256);
    if (n == 0) continue;

    if (ws.count() > 0) {
      ws.binaryAll((uint8_t *)buf, n * sizeof(int16_t));
    }

    xSemaphoreTake(sdMutex, portMAX_DELAY);
    if (recording) {
      size_t space = RECORD_MAX_SAMPLES - recordSamples;
      size_t toWrite = n < space ? n : space;
      if (toWrite > 0) {
        recordFile.write((uint8_t *)buf, toWrite * sizeof(int16_t));
        recordSamples += toWrite;
      }
      if (recordSamples >= RECORD_MAX_SAMPLES) {
        schliesseAufnahmeIntern();  // 2-Minuten-Grenze erreicht -> automatisch beenden
      }
    }
    xSemaphoreGive(sdMutex);
  }
}

void setup() {
  Serial.begin(250000);
  delay(200);

  sdMutex = xSemaphoreCreateMutex();

  SPI.begin(SD_CLK, SD_MISO, SD_MOSI, SD_CS);
  sdReady = SD.begin(SD_CS, SPI);
  if (!sdReady) {
    Serial.println("SD-Karte nicht gefunden - Aufnahmen nicht moeglich (Live-Ansicht funktioniert trotzdem)");
  } else {
    Serial.printf("SD-Karte bereit, %llu MB\n", SD.cardSize() / (1024ULL * 1024ULL));
  }

#if defined(MIC_PIEZO)
  analogReadResolution(12);          // 12 bit, 0..4095 (ist bereits Standard, hier explizit dokumentiert)
  analogSetAttenuation(ADC_11db);    // ~0-3.3V Messbereich; GLOBALE (nicht Pin-)Variante, weil
                                      // analogSetPinAttenuation() den Pin schon als angehaengten
                                      // ADC-Kanal verlangt - der wird aber erst beim ersten
                                      // analogRead() angelegt ("Pin is not configured as analog
                                      // channel"). Name ADC_11db ist zudem stabil ueber
                                      // Arduino-Core-Versionen hinweg (anders als das rohe
                                      // esp-idf-Pendant ADC_ATTEN_DB_11/_12, das je nach
                                      // IDF-Version umbenannt wurde).
#elif defined(MIC_PDM)
  I2S.setPinsPdmRx(PDM_CLK, PDM_DATA);
  if (!I2S.begin(I2S_MODE_PDM_RX, SAMPLE_RATE,
                 I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO)) {
    Serial.println("I2S/PDM init fehlgeschlagen");
    while (true) delay(1000);
  }
#endif

  WiFi.mode(WIFI_AP);
  WiFi.softAP(AP_SSID, AP_PASSWORD);
  Serial.print("Access Point '");
  Serial.print(AP_SSID);
  Serial.print("' gestartet, IP: ");
  Serial.println(WiFi.softAPIP());

  ws.onEvent([](AsyncWebSocket *server, AsyncWebSocketClient *client,
                AwsEventType type, void *arg, uint8_t *data, size_t len) {
    // Nur Live-Streaming vom ESP32 zum Browser, keine eingehenden Nachrichten noetig.
  });
  server.addHandler(&ws);

  server.on("/", HTTP_GET, [](AsyncWebServerRequest *request) {
    request->send(200, "text/html", INDEX_HTML);
  });

  server.on("/start", HTTP_GET, [](AsyncWebServerRequest *request) {
    if (!sdReady) {
      request->send(503, "text/plain", "SD card not ready");
      return;
    }

    xSemaphoreTake(sdMutex, portMAX_DELAY);
    bool schonAktiv = recording;
    bool ok = false;
    String name;
    if (!schonAktiv) {
      name = naechsterDateiname();
      recordFile = SD.open(name, FILE_WRITE);
      ok = (bool)recordFile;
      if (ok) {
        uint8_t hdr[44];
        writeWavHeader(hdr, 0);
        recordFile.write(hdr, 44);
        recordSamples = 0;
        currentRecordName = name;
        recording = true;
      }
    }
    xSemaphoreGive(sdMutex);

    if (schonAktiv) {
      request->send(409, "text/plain", "Recording already in progress");
    } else if (!ok) {
      request->send(500, "text/plain", "Could not create file");
    } else {
      request->send(200, "text/plain", "ok");
    }
  });

  server.on("/stop", HTTP_GET, [](AsyncWebServerRequest *request) {
    xSemaphoreTake(sdMutex, portMAX_DELAY);
    if (recording) {
      schliesseAufnahmeIntern();
    }
    xSemaphoreGive(sdMutex);
    request->send(200, "text/plain", "ok");
  });

  server.on("/status", HTTP_GET, [](AsyncWebServerRequest *request) {
    char json[256];
    snprintf(json, sizeof(json),
             "{\"recording\":%s,\"seconds\":%.1f,\"maxSeconds\":%lu,\"sdReady\":%s,\"file\":\"%s\"}",
             recording ? "true" : "false",
             (double)recordSamples / SAMPLE_RATE,
             (unsigned long)RECORD_MAX_SECONDS,
             sdReady ? "true" : "false",
             currentRecordName.c_str());
    request->send(200, "application/json", json);
  });

  server.on("/list", HTTP_GET, [](AsyncWebServerRequest *request) {
    String json = "[";
    if (sdReady) {
      xSemaphoreTake(sdMutex, portMAX_DELAY);
      File dir = SD.open("/");
      bool erste = true;
      File entry = dir.openNextFile();
      while (entry) {
        String name = entry.name();
        if (!entry.isDirectory() && name.endsWith(".wav")) {
          if (!erste) json += ",";
          erste = false;
          json += "{\"name\":\"" + name + "\",\"bytes\":" + String((uint32_t)entry.size()) + "}";
        }
        entry = dir.openNextFile();
      }
      dir.close();
      xSemaphoreGive(sdMutex);
    }
    json += "]";
    request->send(200, "application/json", json);
  });

  server.on("/download", HTTP_GET, [](AsyncWebServerRequest *request) {
    if (!sdReady || !request->hasParam("file")) {
      request->send(400, "text/plain", "invalid request");
      return;
    }
    String name = request->getParam("file")->value();
    if (!name.startsWith("/")) name = "/" + name;
    if (name.indexOf("..") >= 0) {
      request->send(400, "text/plain", "invalid file name");
      return;
    }
    if (recording && name == currentRecordName) {
      request->send(409, "text/plain", "this recording is still in progress");
      return;
    }

    xSemaphoreTake(sdMutex, portMAX_DELAY);
    bool exists = SD.exists(name);
    size_t fileSize = 0;
    if (exists) {
      File f = SD.open(name);
      fileSize = f.size();
      f.close();
    }
    xSemaphoreGive(sdMutex);

    if (!exists) {
      request->send(404, "text/plain", "not found");
      return;
    }

    AsyncWebServerResponse *response = request->beginResponse(
        "audio/wav", fileSize,
        [name](uint8_t *buffer, size_t maxLen, size_t index) -> size_t {
          xSemaphoreTake(sdMutex, portMAX_DELAY);
          File f = SD.open(name);
          size_t written = 0;
          if (f) {
            f.seek(index);
            written = f.read(buffer, maxLen);
            f.close();
          }
          xSemaphoreGive(sdMutex);
          return written;
        });
    String downloadName = name.startsWith("/") ? name.substring(1) : name;
    response->addHeader("Content-Disposition", "attachment; filename=\"" + downloadName + "\"");
    request->send(response);
  });

  server.on("/delete", HTTP_GET, [](AsyncWebServerRequest *request) {
    if (!sdReady || !request->hasParam("file")) {
      request->send(400, "text/plain", "invalid request");
      return;
    }
    String name = request->getParam("file")->value();
    if (!name.startsWith("/")) name = "/" + name;
    if (name.indexOf("..") >= 0) {
      request->send(400, "text/plain", "invalid file name");
      return;
    }
    if (recording && name == currentRecordName) {
      request->send(409, "text/plain", "this recording is still in progress");
      return;
    }

    xSemaphoreTake(sdMutex, portMAX_DELAY);
    bool exists = SD.exists(name);
    bool removed = exists && SD.remove(name);
    xSemaphoreGive(sdMutex);

    if (!exists) {
      request->send(404, "text/plain", "not found");
    } else if (!removed) {
      request->send(500, "text/plain", "could not delete file");
    } else {
      request->send(200, "text/plain", "ok");
    }
  });

  server.begin();

  xTaskCreatePinnedToCore(audioTask, "audioTask", 4096, nullptr, 2, nullptr, 0);
}

void loop() {
  ws.cleanupClients();
  delay(1000);
}
