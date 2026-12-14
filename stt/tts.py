"""Speak text out loud with Windows' built-in voice (System.Speech; free, offline). No-op elsewhere."""
import os, subprocess


def speak(text, rate=0):
    if os.name != 'nt' or not (text or '').strip(): return False
    safe = text.replace('"', "'").replace('`', "'").replace('$', '')
    script = ('Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; '
              f'$s.Rate = {int(rate)}; $s.Speak("{safe}")')
    subprocess.run(['powershell', '-NoProfile', '-Command', script], timeout=120, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return True
