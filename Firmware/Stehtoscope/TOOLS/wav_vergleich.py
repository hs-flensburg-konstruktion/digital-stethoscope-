#!/usr/bin/env python3
"""
Vergleicht zwei WAV-Aufnahmen des DIY-Stethoskops und bewertet, welche sich
besser fuer die Analyse von Herzgeraeuschen eignet.

Kriterien:
  - Energieanteil im Herzton-Band (20-150 Hz) und im S3/S4-Band (20-70 Hz)
  - Periodizitaet der Einhuellenden (Autokorrelation) - ein echter Herzschlag
    ist regelmaessig, blosses Rauschen/Klopfen/Griffgeraeusche sind es nicht
  - Regelmaessigkeit der erkannten Schlag-Intervalle (Variationskoeffizient)
  - Geschaetztes Signal-Rausch-Verhaeltnis (Puls- vs. Grundrauschpegel)
  - Clipping-Anteil

Benutzung:
    python wav_vergleich.py aufnahme_a.wav aufnahme_b.wav [ausgabe_ordner]

Abhaengigkeiten:
    pip install numpy scipy matplotlib
"""

import sys
import os
import numpy as np
from scipy.signal import find_peaks, correlate
import matplotlib
import matplotlib.pyplot as plt

# wav_analyse.py liegt im selben Ordner - Lade- und Bandenergie-Logik wiederverwenden
from wav_analyse import lade_wav, bandenergie


def einhuellende(fs, x, glaettung_s=0.01):
    """Betrags-Einhuellende mit leichter Glaettung (gleitender Mittelwert)."""
    fenster = max(1, int(fs * glaettung_s))
    kernel = np.ones(fenster) / fenster
    return np.convolve(np.abs(x), kernel, mode="same")


def periodizitaet(fs, x, min_bpm=40, max_bpm=150):
    """Wie regelmaessig/periodisch die Einhuellende ist: 0 = zufaellig, ~1 = perfekt periodisch.
    Basiert auf der Autokorrelation im fuer einen Herzschlag plausiblen Lag-Bereich."""
    env = einhuellende(fs, x)
    env = env - np.mean(env)

    lag_min = int(fs * 60.0 / max_bpm)
    lag_max = min(int(fs * 60.0 / min_bpm), len(env) - 1)
    if lag_max <= lag_min:
        return 0.0, None

    # method="fft" ist entscheidend: die direkte Methode ist O(n^2) und braucht
    # bei 720.000 Samples (90s bei 8kHz) mehrere Minuten statt Sekundenbruchteilen.
    autokorr = correlate(env, env, mode="full", method="fft")
    mitte = len(autokorr) // 2
    autokorr = autokorr[mitte:]
    autokorr = autokorr / (autokorr[0] + 1e-12)

    ausschnitt = autokorr[lag_min:lag_max]
    bester_lag = lag_min + int(np.argmax(ausschnitt))
    score = float(np.clip(ausschnitt.max(), 0.0, 1.0))
    bpm = 60.0 * fs / bester_lag
    return score, bpm


def schlag_intervalle(fs, x):
    """Erkennt einzelne Schlaege in der Einhuellenden und misst deren Regelmaessigkeit.
    Gibt (bpm, variationskoeffizient, anzahl_schlaege) zurueck, oder (None, None, 0)
    falls zu wenige Schlaege erkannt wurden."""
    env = einhuellende(fs, x)
    peaks, _ = find_peaks(env, height=np.max(env) * 0.3, distance=fs * 0.3)
    if len(peaks) < 3:
        return None, None, len(peaks)
    intervalle = np.diff(peaks) / fs
    bpm = 60.0 / np.median(intervalle)
    cv = float(np.std(intervalle) / np.mean(intervalle))
    return bpm, cv, len(peaks)


def snr_schaetzung(fs, x):
    """Grobe Schaetzung des Signal-Rausch-Verhaeltnisses in dB: Pegel der lautesten
    10% der Einhuellenden (Pulse) gegen den Pegel der leisesten 50% (Grundrauschen)."""
    env = einhuellende(fs, x)
    signal_pegel = np.mean(env[env >= np.percentile(env, 90)])
    rausch_pegel = np.mean(env[env <= np.percentile(env, 50)])
    if rausch_pegel <= 0:
        return 0.0
    return float(20 * np.log10(signal_pegel / rausch_pegel))


def metriken_berechnen(pfad):
    fs, x, kanaele, bittiefe, dtype = lade_wav(pfad)
    dauer = len(x) / fs

    rms = np.sqrt(np.mean(x ** 2))
    rms_dbfs = 20 * np.log10(rms + 1e-12)
    clipping_pct = float(np.mean(np.abs(x) > 0.99) * 100)

    herzband_pct = bandenergie(fs, x, 20, 150)
    s3s4_pct = bandenergie(fs, x, 20, 70)

    period_score, period_bpm = periodizitaet(fs, x)
    peak_bpm, intervall_cv, n_schlaege = schlag_intervalle(fs, x)
    snr_db = snr_schaetzung(fs, x)

    return {
        "pfad": pfad,
        "fs": fs,
        "x": x,
        "dauer": dauer,
        "rms_dbfs": rms_dbfs,
        "clipping_pct": clipping_pct,
        "herzband_pct": herzband_pct,
        "s3s4_pct": s3s4_pct,
        "periodizitaet": period_score,
        "periodizitaet_bpm": period_bpm,
        "peak_bpm": peak_bpm,
        "intervall_cv": intervall_cv,
        "n_schlaege": n_schlaege,
        "snr_db": snr_db,
    }


def bewerten(m):
    """Wandelt Rohmetriken in Teil-Scores 0-1 um, gewichtet sie und gibt den
    Gesamt-Score (0-100) sowie die Einzel-Scores zurueck."""
    score_herzband = min(m["herzband_pct"] / 80.0, 1.0)
    score_s3s4 = min(m["s3s4_pct"] / 60.0, 1.0)
    score_periodizitaet = np.clip(m["periodizitaet"], 0.0, 1.0)
    score_regelmaessigkeit = (
        1.0 - min(m["intervall_cv"], 1.0) if m["intervall_cv"] is not None else 0.0
    )
    score_snr = min(max(m["snr_db"], 0.0) / 30.0, 1.0)
    score_clipping = max(0.0, 1.0 - m["clipping_pct"] / 2.0)

    # (Score 0-1, Gewicht) - Periodizitaet/Regelmaessigkeit zaehlen am meisten,
    # weil sie am direktesten zeigen, ob ueberhaupt ein echter Herzschlag drinsteckt.
    teile = {
        "Herzton-Band (20-150 Hz)": (score_herzband, 1.0),
        "S3/S4-Band (20-70 Hz)": (score_s3s4, 1.0),
        "Periodizitaet": (score_periodizitaet, 2.0),
        "Schlag-Regelmaessigkeit": (score_regelmaessigkeit, 1.5),
        "Signal-Rausch-Verhaeltnis": (score_snr, 1.0),
        "kein Clipping": (score_clipping, 1.0),
    }
    gesamt = sum(s * w for s, w in teile.values())
    max_gesamt = sum(w for _, w in teile.values())
    return 100.0 * gesamt / max_gesamt, teile


def drucke_bericht(mA, mB, scoreA, teileA, scoreB, teileB):
    nameA = os.path.basename(mA["pfad"])
    nameB = os.path.basename(mB["pfad"])

    print("=" * 70)
    print(f"{'':28}{nameA:>18}{nameB:>18}")
    print("-" * 70)

    def zeile(label, wertA, wertB, fmt="{:.1f}"):
        print(f"{label:28}{fmt.format(wertA):>18}{fmt.format(wertB):>18}")

    zeile("Dauer [s]", mA["dauer"], mB["dauer"])
    zeile("RMS-Pegel [dBFS]", mA["rms_dbfs"], mB["rms_dbfs"])
    zeile("Clipping [%]", mA["clipping_pct"], mB["clipping_pct"], "{:.3f}")
    zeile("Herzton-Band [%]", mA["herzband_pct"], mB["herzband_pct"])
    zeile("S3/S4-Band [%]", mA["s3s4_pct"], mB["s3s4_pct"])
    zeile("Periodizitaet [0-1]", mA["periodizitaet"], mB["periodizitaet"], "{:.2f}")
    zeile("SNR-Schaetzung [dB]", mA["snr_db"], mB["snr_db"])

    print(f"{'Erkannte Schlaege':28}{mA['n_schlaege']:>18}{mB['n_schlaege']:>18}")
    bpmA = f"{mA['peak_bpm']:.0f}" if mA["peak_bpm"] else "n/a"
    bpmB = f"{mB['peak_bpm']:.0f}" if mB["peak_bpm"] else "n/a"
    print(f"{'Puls (Peak-Erkennung)':28}{bpmA:>18}{bpmB:>18}")

    print("-" * 70)
    print("Gewichtete Teil-Scores (0-1):")
    for label in teileA:
        wA, _ = teileA[label]
        wB, _ = teileB[label]
        zeile("  " + label, wA, wB, "{:.2f}")

    print("-" * 70)
    zeile("GESAMT-SCORE (0-100)", scoreA, scoreB)
    print("=" * 70)

    if abs(scoreA - scoreB) < 2.0:
        print("Ergebnis: Beide Aufnahmen sind etwa gleichwertig fuer Herzgeraeusche.")
    else:
        gewinner, verlierer = (nameA, nameB) if scoreA > scoreB else (nameB, nameA)
        print(f"Ergebnis: '{gewinner}' ist besser geeignet als '{verlierer}'.")

        # Groesste Einzel-Unterschiede als Begruendung nennen
        diffs = []
        for label in teileA:
            wA, _ = teileA[label]
            wB, _ = teileB[label]
            diffs.append((label, wA - wB if scoreA > scoreB else wB - wA))
        diffs.sort(key=lambda d: d[1], reverse=True)
        print("Wichtigste Gruende:")
        for label, diff in diffs[:3]:
            if diff > 0.02:
                print(f"  - {label}: deutlich staerker")
    print("=" * 70)


def plot_vergleich(mA, mB, ausgabe_pfad):
    fig = plt.figure(figsize=(13, 11))
    gitter = fig.add_gridspec(3, 2, height_ratios=[1, 1, 1.2])

    for spalte, m in enumerate((mA, mB)):
        fs, x = m["fs"], m["x"]
        t = np.arange(len(x)) / fs
        name = os.path.basename(m["pfad"])

        # Zeile 1: gesamte Wellenform
        ax = fig.add_subplot(gitter[0, spalte])
        ax.plot(t, x, linewidth=0.4, color="#2a6f97")
        ax.set_title(name)
        ax.set_xlabel("Zeit [s]")
        ax.set_ylabel("Amplitude")
        ax.grid(alpha=0.3)

        # Zeile 2: Zoom auf die ersten 8s + erkannte Schlaege markiert
        ax2 = fig.add_subplot(gitter[1, spalte])
        zoom_s = min(8.0, m["dauer"])
        n_zoom = int(zoom_s * fs)
        env = einhuellende(fs, x[:n_zoom])
        ax2.plot(t[:n_zoom], x[:n_zoom], linewidth=0.6, color="#2a6f97", label="Signal")
        ax2.plot(t[:n_zoom], env, linewidth=1.2, color="#c9184a", label="Einhuellende")
        peaks, _ = find_peaks(env, height=np.max(env) * 0.3, distance=fs * 0.3)
        ax2.plot(t[:n_zoom][peaks], env[peaks], "o", color="#f4a261", markersize=5, label="erkannte Schlaege")
        ax2.set_title(f"Zoom 0-{zoom_s:.0f}s")
        ax2.set_xlabel("Zeit [s]")
        ax2.grid(alpha=0.3)
        ax2.legend(fontsize=7, loc="upper right")

    # Zeile 3: Frequenzspektren (Welch) beider Aufnahmen ueberlagert
    from scipy import signal as scipy_signal
    ax3 = fig.add_subplot(gitter[2, :])
    for m, farbe in ((mA, "#3a86ff"), (mB, "#c9184a")):
        f, Pxx = scipy_signal.welch(m["x"], m["fs"], nperseg=min(8192, len(m["x"])))
        Pxx_db = 10 * np.log10(Pxx + 1e-12)
        ax3.semilogx(f, Pxx_db, color=farbe, label=os.path.basename(m["pfad"]))
    ax3.axvspan(20, 150, color="#ffd166", alpha=0.2, label="Herztoene 20-150 Hz")
    ax3.axvspan(20, 70, color="#f4a261", alpha=0.25, label="S3/S4 20-70 Hz")
    ax3.set_title("Frequenzspektrum (Welch) im Vergleich")
    ax3.set_xlabel("Frequenz [Hz]")
    ax3.set_ylabel("Leistung [dB]")
    ax3.set_xlim(10, min(mA["fs"], mB["fs"]) / 2)
    ax3.grid(alpha=0.3, which="both")
    ax3.legend(fontsize=8, loc="upper right")

    fig.suptitle("Vergleich: " + os.path.basename(mA["pfad"]) + "  vs.  " + os.path.basename(mB["pfad"]), fontsize=13)
    plt.tight_layout(rect=[0, 0, 1, 0.96])
    plt.savefig(ausgabe_pfad, dpi=130)
    print(f"Grafik gespeichert: {ausgabe_pfad}")
    if matplotlib.get_backend().lower() != "agg":
        plt.show()


def main():
    if len(sys.argv) < 3:
        print("Benutzung: python wav_vergleich.py aufnahme_a.wav aufnahme_b.wav [ausgabe_ordner]")
        sys.exit(1)

    pfad_a, pfad_b = sys.argv[1], sys.argv[2]
    for p in (pfad_a, pfad_b):
        if not os.path.exists(p):
            print(f"Datei nicht gefunden: {p}")
            sys.exit(1)

    ausgabe_ordner = sys.argv[3] if len(sys.argv) > 3 else os.path.dirname(pfad_a)
    os.makedirs(ausgabe_ordner, exist_ok=True)

    mA = metriken_berechnen(pfad_a)
    mB = metriken_berechnen(pfad_b)

    scoreA, teileA = bewerten(mA)
    scoreB, teileB = bewerten(mB)

    drucke_bericht(mA, mB, scoreA, teileA, scoreB, teileB)

    basisA = os.path.splitext(os.path.basename(pfad_a))[0]
    basisB = os.path.splitext(os.path.basename(pfad_b))[0]
    ausgabe = os.path.join(ausgabe_ordner, f"vergleich_{basisA}_vs_{basisB}.png")
    plot_vergleich(mA, mB, ausgabe)


if __name__ == "__main__":
    main()
