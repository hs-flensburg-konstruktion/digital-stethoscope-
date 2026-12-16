#!/usr/bin/env python3
"""
WAV-Analyse fuer das DIY-Stethoskop-Projekt.

Untersucht eine WAV-Aufnahme und zeigt:
  - Metadaten (Samplerate, Kanaele, Bittiefe, Dauer, Pegel)
  - Wellenform ueber die Zeit
  - Fourier-Transformation (FFT) mit voller Frequenzaufloesung
  - Frequenzspektrum (Welch, gemittelt/geglaettet) mit Zoom auf Herzton-Bereich
  - Spektrogramm (Zeit-Frequenz-Darstellung)
  - Energieverteilung in fuer Auskultation relevanten Baendern

Besonderer Fokus liegt auf dem Bereich unter ~150 Hz (Herztoene S1-S4)
und darauf, wo der Mikrofon-Rolloff die tiefen Anteile abschneidet.

Benutzung:
    python wav_analyse.py aufnahme.wav [ausgabe_ordner]

Abhaengigkeiten:
    pip install numpy scipy matplotlib
"""

import sys
import os
import numpy as np
from scipy.io import wavfile
from scipy import signal
import matplotlib
import matplotlib.pyplot as plt


def lade_wav(pfad):
    """Liest eine WAV-Datei und normalisiert sie auf float [-1, 1]."""
    fs, daten = wavfile.read(pfad)
    original_dtype = daten.dtype

    # In float [-1, 1] umwandeln, abhaengig vom Ausgangs-Datentyp
    if daten.dtype == np.int16:
        bittiefe = 16
        daten = daten.astype(np.float32) / 32768.0
    elif daten.dtype == np.int32:
        bittiefe = 32
        daten = daten.astype(np.float32) / 2147483648.0
    elif daten.dtype == np.uint8:
        bittiefe = 8
        daten = (daten.astype(np.float32) - 128) / 128.0
    else:  # bereits float
        bittiefe = daten.dtype.itemsize * 8
        daten = daten.astype(np.float32)

    # Stereo -> Mono (Mittelwert), falls noetig
    if daten.ndim > 1:
        kanaele = daten.shape[1]
        mono = daten.mean(axis=1)
    else:
        kanaele = 1
        mono = daten

    return fs, mono, kanaele, bittiefe, original_dtype


def bandenergie(fs, x, f_lo, f_hi):
    """Anteil der Signalenergie im Frequenzband [f_lo, f_hi) in Prozent."""
    f, Pxx = signal.welch(x, fs, nperseg=min(4096, len(x)))
    gesamt = np.trapezoid(Pxx, f)
    if gesamt <= 0:
        return 0.0
    maske = (f >= f_lo) & (f < f_hi)
    band = np.trapezoid(Pxx[maske], f[maske])
    return 100.0 * band / gesamt


def main():
    if len(sys.argv) < 2:
        print("Benutzung: python wav_analyse.py aufnahme.wav [ausgabe_ordner]")
        sys.exit(1)

    pfad = sys.argv[1]
    if not os.path.exists(pfad):
        print(f"Datei nicht gefunden: {pfad}")
        sys.exit(1)

    ausgabe_ordner = sys.argv[2] if len(sys.argv) > 2 else os.path.dirname(pfad)

    fs, x, kanaele, bittiefe, dtype = lade_wav(pfad)
    dauer = len(x) / fs

    # --- Metadaten ausgeben ---------------------------------------------
    print("=" * 55)
    print(f"Datei:        {os.path.basename(pfad)}")
    print(f"Samplerate:   {fs} Hz")
    print(f"Kanaele:      {kanaele} ({'Mono' if kanaele == 1 else 'Stereo -> gemittelt'})")
    print(f"Bittiefe:     {bittiefe} bit ({dtype})")
    print(f"Samples:      {len(x)}")
    print(f"Dauer:        {dauer:.2f} s")
    print(f"Max-Amplitude:{np.max(np.abs(x)):.4f} (0 dBFS = 1.0)")
    rms = np.sqrt(np.mean(x ** 2))
    print(f"RMS-Pegel:    {20 * np.log10(rms + 1e-12):.1f} dBFS")

    # Clipping-Pruefung
    clipping = np.mean(np.abs(x) > 0.99) * 100
    if clipping > 0.1:
        print(f"WARNUNG:      {clipping:.2f}% der Samples nahe Vollausschlag (Clipping?)")

    # --- Energieverteilung in Auskultations-Baendern --------------------
    print("-" * 55)
    print("Energieanteil pro Frequenzband:")
    baender = [
        ("S3/S4 tief   ", 20, 70),
        ("Herztoene    ", 20, 150),
        ("Uebergang    ", 150, 500),
        ("Lungengeraeu.", 500, 2500),
        ("Hochfrequent ", 2500, fs / 2),
    ]
    for name, lo, hi in baender:
        if hi > fs / 2:
            hi = fs / 2
        anteil = bandenergie(fs, x, lo, hi)
        balken = "#" * int(anteil / 2)
        print(f"  {name} {lo:>5.0f}-{hi:>5.0f} Hz: {anteil:5.1f}% {balken}")
    print("=" * 55)

    # --- Plots ----------------------------------------------------------
    fig, achsen = plt.subplots(4, 1, figsize=(11, 12))
    fig.suptitle(f"WAV-Analyse: {os.path.basename(pfad)}", fontsize=13)

    # 1) Wellenform
    t = np.arange(len(x)) / fs
    achsen[0].plot(t, x, linewidth=0.5, color="#2a6f97")
    achsen[0].set_title("Wellenform")
    achsen[0].set_xlabel("Zeit [s]")
    achsen[0].set_ylabel("Amplitude")
    achsen[0].grid(alpha=0.3)
    achsen[0].set_xlim(0, dauer)

    # 2) Fourier-Transformation (FFT) ueber das gesamte Signal, volle Aufloesung
    fenster = np.hanning(len(x))  # gegen Spektral-Leckage an den Raendern
    fft_werte = np.fft.rfft(x * fenster)
    fft_freq = np.fft.rfftfreq(len(x), d=1.0 / fs)
    fft_db = 20 * np.log10(np.abs(fft_werte) / len(x) + 1e-12)
    achsen[1].semilogx(fft_freq, fft_db, color="#3a86ff", linewidth=0.6)
    achsen[1].set_title("Fourier-Transformation (FFT, volle Aufloesung)")
    achsen[1].set_xlabel("Frequenz [Hz]")
    achsen[1].set_ylabel("Amplitude [dB]")
    achsen[1].set_xlim(10, fs / 2)
    achsen[1].grid(alpha=0.3, which="both")
    achsen[1].axvspan(20, 150, color="#ffd166", alpha=0.25, label="Herztoene 20-150 Hz")
    achsen[1].axvspan(20, 70, color="#f4a261", alpha=0.3, label="S3/S4 20-70 Hz")
    achsen[1].legend(fontsize=8, loc="upper right")

    # 3) Frequenzspektrum (Welch) - gemittelte/geglaettete Leistungsdichte
    f, Pxx = signal.welch(x, fs, nperseg=min(8192, len(x)))
    Pxx_db = 10 * np.log10(Pxx + 1e-12)
    achsen[2].semilogx(f, Pxx_db, color="#c9184a")
    achsen[2].set_title("Frequenzspektrum (Welch, gemittelt) - achte auf den Abfall unter ~100 Hz")
    achsen[2].set_xlabel("Frequenz [Hz]")
    achsen[2].set_ylabel("Leistung [dB]")
    achsen[2].set_xlim(10, fs / 2)
    achsen[2].grid(alpha=0.3, which="both")
    # Markiere den Herzton-Bereich
    achsen[2].axvspan(20, 150, color="#ffd166", alpha=0.25, label="Herztoene 20-150 Hz")
    achsen[2].axvspan(20, 70, color="#f4a261", alpha=0.3, label="S3/S4 20-70 Hz")
    achsen[2].legend(fontsize=8, loc="upper right")

    # 4) Spektrogramm, Fokus auf den unteren Frequenzbereich
    f_sg, t_sg, Sxx = signal.spectrogram(x, fs, nperseg=min(2048, len(x)))
    Sxx_db = 10 * np.log10(Sxx + 1e-12)
    obergrenze = min(2500, fs / 2)  # tiefe Toene sind hier das Interessante
    maske = f_sg <= obergrenze
    pcm = achsen[3].pcolormesh(t_sg, f_sg[maske], Sxx_db[maske], shading="gouraud", cmap="magma")
    achsen[3].set_title(f"Spektrogramm (0-{obergrenze:.0f} Hz)")
    achsen[3].set_xlabel("Zeit [s]")
    achsen[3].set_ylabel("Frequenz [Hz]")
    fig.colorbar(pcm, ax=achsen[3], label="dB")

    plt.tight_layout(rect=[0, 0, 1, 0.97])

    # Als PNG speichern (Standard: neben der WAV-Datei, sonst im uebergebenen Ordner)
    os.makedirs(ausgabe_ordner, exist_ok=True)
    basisname = os.path.splitext(os.path.basename(pfad))[0] + "_analyse.png"
    ausgabe = os.path.join(ausgabe_ordner, basisname)
    plt.savefig(ausgabe, dpi=130)
    print(f"Grafik gespeichert: {ausgabe}")
    if matplotlib.get_backend().lower() != "agg":
        plt.show()


if __name__ == "__main__":
    main()
