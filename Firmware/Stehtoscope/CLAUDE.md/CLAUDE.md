# CLAUDE.md – DIY Elektronisches Stethoskop

> Kontext-Datei für Claude Code. Enthält den aktuellen Stand des Projekts,
> die getroffenen technischen Entscheidungen und die kritischen Fallstricke.

## Projektziel

DIY-Elektronikstethoskop auf ESP32-Basis. Es soll den **gesamten Bereich klinischer
Auskultationsgeräusche** aufnehmen, aufzeichnen, visualisieren und **drahtlos an ein
Smartphone** übertragen:

- Herztöne S1–S4 und Herzgeräusche (Murmurs)
- Atem-/Lungengeräusche
- Darmgeräusche

Besonderes Interesse: die Aufnahme so weit wie möglich in den **S3/S4-Bereich (~20–70 Hz)**
auszudehnen.

**Kein Medizinprodukt** – Bastel-, Signalverarbeitungs- und Lernprojekt, nicht für Diagnostik.

## Hardware (aktueller Stand)

- **Board:** Waveshare **ESP32-S3-Zero** (Chip: ESP32-S3FH4R2, Dual-Core LX7 @ 240 MHz)
  - 4 MB Flash, **2 MB PSRAM (QSPI / Quad-Mode)**
  - GPIO21 ist fest mit der WS2812-RGB-LED verbunden → **nicht verwenden**
  - GPIO33–GPIO37 sind nicht herausgeführt (intern für PSRAM reserviert)
  - Kein USB-UART-Chip, natives USB über Type-C; Flashen ggf. mit BOOT (GPIO0) + RESET
- **Mikrofon:** Soldered **SPK0641HT4H** (Syntiant/Knowles), **PDM-Interface**
  - Bekannte Grenze: interner Vent erzeugt einen akustischen Hochpass-Rolloff bei
    **~60–100 Hz** → S3/S4 sind mit diesem Sensor physikalisch kaum zuverlässig erfassbar,
    unabhängig vom akustischen Frontend.

## Audio-Konfiguration

- **8 kHz, 16 bit, mono**
- **Hochpassfilter AUS** – kritisch: `mic.setHPF(false)`
  Der Beispiel-Sketch von Soldered setzt `setHPF(true)`; das schneidet genau den
  Frequenzbereich der Herztöne weg und **muss deaktiviert werden**.
- Digitalen Gain je nach Pegel setzen (Herztöne sind sehr leise), z. B. `mic.setGainDb(...)`.
- Datenrate bei 8 kHz/16 bit mono: 16 kB/s ≈ **0,96 MB/Minute**.

Begründung der Rate: Herztöne konzentrieren sich unter 150 Hz, Lungengeräusche reichen
bis ~2.500 Hz. 8 kHz (Nyquist 4 kHz) reicht dafür; höhere Raten kosten nur Speicher.
Falls gezielt Lunge aufgenommen wird, kann 16 kHz sinnvoll sein.

## Verkabelung (SPK0641HT4H → ESP32-S3-Zero)

| Mikrofon-Breakout | ESP32-S3-Zero | Hinweis                                   |
|-------------------|---------------|-------------------------------------------|
| VCC / 3V3         | 3V3 (OUT)     | **nicht 5 V** – Sensor läuft 1,6–3,6 V    |
| GND               | GND           |                                           |
| CLK               | GP1           | Takt vom ESP32 zum Mic (~1–3 MHz)         |
| DATA              | GP2           | PDM-Bitstream vom Mic zum ESP32           |
| SEL               | GND           | Low = rechter Kanal (intern pull-down)    |

CLK/DATA sind über die GPIO-Matrix frei wählbar; GP1/GP2 sind nur ein sauberer Vorschlag.
GP21 und (möglichst) TX/RX meiden. Die im Code definierten Pins müssen zur Verdrahtung passen.

## Speicher-Strategie

- **SD-Karte wird bewusst vermieden.**
- **Bevorzugt: PSRAM-Puffer.** Board hat 2 MB QSPI-PSRAM.
  - Muss aktiviert werden (siehe PlatformIO-Setup) – ist per Default aus.
  - Realistisch nutzbar nach Abzug von WLAN-Stack/Webserver: **~90–110 s** Rohaudio
    bei 8 kHz/16 bit. (Die „mehrere Minuten"-Annahme galt für 8-MB-PSRAM-Boards; hier
    sind es nur 2 MB.)
- **Fallback: LittleFS** im Flash (~90–150 s je nach Partitionierung).

## Drahtlos-Architektur (Zielbild)

- Browser-basiertes UI, direkt vom ESP32 gehostet (Access Point **oder** Station Mode).
- HTTP-Endpunkte: `/start`, `/stop`, `/list`, `/dl`.
- **FreeRTOS Dual-Core-Split:** Aufnahme auf **Core 0**, Webserver auf **Core 1** (Robustheit).
- Caveat bei direktem Browser-Streaming: die WAV-Header haben dann falsche Chunk-Größen –
  die meisten Player kommen damit klar, manche lehnen die Datei ab.

## PlatformIO-Setup

Es gibt keine dedizierte Board-Definition „waveshare-esp32-s3-zero". Generisches
`esp32-s3-devkitc-1` nehmen und Flash/PSRAM passend einstellen:

```ini
[env:esp32-s3-zero]
platform = espressif32
board = esp32-s3-devkitc-1
framework = arduino
board_build.mcu = esp32s3
board_build.flash_size = 4MB
board_build.psram_type = qspi     ; QSPI, NICHT opi (opi crasht auf diesem Board)
build_flags =
    -DBOARD_HAS_PSRAM
monitor_speed = 115200
```

`-DBOARD_HAS_PSRAM` + `psram_type = qspi` ist das Äquivalent zum „QSPI PSRAM"-Schalter
der Arduino IDE.

## Mögliches Upgrade: Mikrofon

- **Infineon IM69D130** ist die klare Empfehlung, falls S3/S4 wichtiger werden:
  - PDM-Interface (**gleiche Schnittstelle** wie jetzt → minimale Code-Änderung, quasi Drop-in)
  - Tiefton-Rolloff **~28 Hz**, Bereich 20 Hz–20 kHz, SNR 69 dB(A)
- I2S-Alternativen (TDK ICS-43434 ~60 Hz, Knowles SPH0645LM4H ~50 Hz) bringen im
  Tiefton **kaum Vorteil** – nicht wechseln.
- Akustisches Frontend (Trichter/Bell-Kammer) hebt den Tiefton-Pegel über das Rauschen,
  kann aber den **elektronischen Rolloff des Sensors nicht überwinden**.

## Referenz: Frequenzbereiche der Auskultation

- Herztöne S1/S2: ~20–150 Hz (Hauptenergie < 100 Hz)
- Herzgeräusche/Murmurs: bis ~600 Hz
- Lungengeräusche: ~50–2.500 Hz
- Darmgeräusche: ~100–1.500 Hz

## Arbeitsweise / Präferenzen

- Konkrete, verifizierte Specs bevorzugt (Datenblattwerte, explizite Frequenzangaben).
- Optionen systematisch durchgehen, bevor etwas festgelegt wird.
- Klar sagen, wenn eine Option sich nicht lohnt.
