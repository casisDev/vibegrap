#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VibeGrap - interface gráfica moderna para o yt-dlp.

Recursos: análise do link com miniatura, escolha de qualidade, faixa(s) de áudio,
legendas, playlist (escolher itens), trecho do vídeo, fila de downloads com
progresso total (itens, bytes, velocidade, tempo restante), cookies do navegador,
limite de velocidade, proxy, tema claro/escuro e gerenciador de ferramentas
(ffmpeg, Deno e atualização do yt-dlp).

Executar como script:  python ytdlp_gui.py
Instalador (Windows):  veja o README.md
"""

import ctypes
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import traceback
import urllib.request
import webbrowser
import zipfile
from tkinter import filedialog, messagebox

APP_NAME = "VibeGrap"
IS_WIN = sys.platform == "win32"
FROZEN = getattr(sys, "frozen", False)

# Em modo "janela" (sem console) o PyInstaller deixa stdout/stderr como None.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

try:
    import customtkinter as ctk
except ImportError:
    _r = tk.Tk()
    _r.withdraw()
    messagebox.showerror("Componente ausente", 'Instale com:\n\npip install customtkinter pillow "yt-dlp[default]"')
    raise SystemExit(1)

try:
    from PIL import Image, ImageOps
except ImportError:  # miniaturas e logo são opcionais
    Image = ImageOps = None


# ---------------------------------------------------------------- pastas
def resource_path(rel):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def _read_asset(name, default=""):
    try:
        with open(resource_path(os.path.join("assets", name)), encoding="utf-8") as f:
            return f.read().strip() or default
    except OSError:
        return default


# Gravados pelo GitHub Actions na hora de montar o instalador (veja .github/workflows/build.yml).
# Em execução a partir do código-fonte, os arquivos não existem e a atualização automática fica desligada.
APP_VERSION = _read_asset("version.txt", "2.0.0")
UPDATE_REPO = _read_asset("update_repo.txt")  # "dono/repositorio"
UPDATE_API = "https://api.github.com"
INSTALLER_ARGS = ["/SILENT", "/CLOSEAPPLICATIONS"]
# "Impressão digital" das bibliotecas embutidas (Python, Pillow, customtkinter...). Só quando ela é igual à da
# versão nova dá para atualizar apenas o VibeGrap.exe + assets (pacote leve); senão baixa o instalador completo.
APP_BASE = _read_asset("base_id.txt")
PATCH_FILES = ("VibeGrap.exe", "LICENSE", "THIRD_PARTY_NOTICES.md")  # o que o pacote leve pode trazer...
PATCH_DIR = "_internal/assets/"                                      # ...mais tudo desta pasta
PATCH_MAX_BYTES = 150 * 1024 * 1024


def _data_dir():
    if IS_WIN:
        base = os.environ.get("APPDATA")
    else:
        base = os.environ.get("XDG_CONFIG_HOME")
    base = base or os.path.join(os.path.expanduser("~"), ".config")
    path = os.path.join(base, "VibeGrap")
    os.makedirs(os.path.join(path, "bin"), exist_ok=True)
    return path


DATA_DIR = _data_dir()
BIN_DIR = os.path.join(DATA_DIR, "bin")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
# Cópia atualizada do yt-dlp (arquivo "zipapp" oficial). Se existir, tem prioridade
# sobre a versão embutida no programa - assim dá para atualizar sem reinstalar.
UPDATE_ZIPAPP = os.path.join(DATA_DIR, "yt-dlp")


def _apply_pending_ytdlp():
    """Uma atualização baixada fica em 'yt-dlp.new' e só entra no lugar na abertura seguinte.
    (Trocar o arquivo com o programa rodando poderia misturar versões.)"""
    new = UPDATE_ZIPAPP + ".new"
    if not os.path.isfile(new):
        return
    try:
        if zipfile.is_zipfile(new):
            os.replace(new, UPDATE_ZIPAPP)
        else:
            os.remove(new)
    except OSError:
        pass


def _import_ytdlp():
    import importlib

    _apply_pending_ytdlp()
    if os.path.isfile(UPDATE_ZIPAPP) and zipfile.is_zipfile(UPDATE_ZIPAPP):
        sys.path.insert(0, UPDATE_ZIPAPP)
        try:
            mod = importlib.import_module("yt_dlp")
            importlib.import_module("yt_dlp.version")
            return mod
        except Exception:
            try:
                sys.path.remove(UPDATE_ZIPAPP)
            except ValueError:
                pass
            for name in [n for n in sys.modules if n == "yt_dlp" or n.startswith("yt_dlp.")]:
                del sys.modules[name]
    mod = importlib.import_module("yt_dlp")
    importlib.import_module("yt_dlp.version")
    return mod


try:
    yt_dlp = _import_ytdlp()
except ImportError:
    _r = tk.Tk()
    _r.withdraw()
    messagebox.showerror("yt-dlp não encontrado", 'Instale com:\n\npip install -U "yt-dlp[default]"')
    raise SystemExit(1)

YTDLP_VERSION = yt_dlp.version.__version__


# ---------------------------------------------------------------- constantes
TEMPLATES = {
    "Título": "%(title)s.%(ext)s",
    "Título [id]": "%(title)s [%(id)s].%(ext)s",
    "Canal - Título": "%(uploader)s - %(title)s.%(ext)s",
    "Nº - Título (playlists)": "%(playlist_index&{} - |)s%(title)s.%(ext)s",
}


def build_outtmpl(template, playlist_folder=False, is_playlist=False):
    """Modelo do nome do arquivo, já com a subpasta da playlist quando for o caso.

    A pasta é decidida aqui, e não com o "&" dentro do modelo, porque o yt-dlp sanitiza
    a barra desse trecho e ela virava um "⧸" no meio do nome do arquivo (tudo ficava
    solto na pasta de destino)."""
    tpl = TEMPLATES.get(template, TEMPLATES["Título"])
    if playlist_folder and is_playlist:
        tpl = "%(playlist_title|Playlist)s/" + tpl
    return tpl


BROWSERS = ["Nenhum", "chrome", "firefox", "edge", "brave", "opera", "vivaldi", "chromium", "safari"]
CONTAINERS = ["mp4", "mkv", "webm"]
AUDIO_FORMATS = ["mp3", "m4a", "opus", "flac", "wav", "original"]
AUDIO_BITRATES = ["128", "192", "256", "320"]
GENERIC_QUALITIES = ["Melhor disponível", "2160p", "1440p", "1080p", "720p", "480p", "360p", "240p"]
BEST = GENERIC_QUALITIES[0]
MODE_LABELS = {"Vídeo + áudio": "video", "Só áudio": "audio"}
THEMES = {"Sistema": "system", "Claro": "light", "Escuro": "dark"}
FINAL_STATES = ("Concluído", "Concluído com avisos", "Erro", "Cancelado")

ABOUT_TEXT = (
    "Desenvolvido por casisDev. Interface para o yt-dlp: o trabalho pesado é feito por yt-dlp, FFmpeg, Deno, "
    "customtkinter e outros projetos livres.\n"
    "É um programa de “vibe coding”: criado com assistência de IA (Claude, da Anthropic), com testes automáticos mas "
    "sem auditoria profissional, e oferecido sem garantias.\n"
    "Baixe apenas conteúdo que você tem o direito de baixar e respeite os termos de serviço dos sites. "
    "Não é afiliado ao projeto yt-dlp, ao YouTube nem a nenhum outro citado."
)

FFMPEG_URLS = [
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
]
DENO_URL = "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"
YTDLP_ZIPAPP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp"
YTDLP_SUMS_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS"
YTDLP_LATEST_API = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
HISTORY_MAX = 500
HISTORY_BATCH = 12      # itens desenhados por vez: cada cartão do histórico tem vários widgets
HISTORY_SHOWN_MAX = 100  # limite da lista na tela; a busca encontra o resto

DEFAULT_CFG = {
    "folder": os.path.join(os.path.expanduser("~"), "Downloads"),
    "mode": "video",
    "container": "mp4",
    "audio_fmt": "mp3",
    "audio_q": "192",
    "template": "Título",
    "playlist_folder": True,
    "browser": "Nenhum",
    "cookiefile": "",
    "proxy": "",
    "limit": "",
    "meta": True,
    "thumb": False,
    "overwrite": False,
    "theme": "Sistema",
    "auto_update": True,
    "auto_ytdlp": True,
    "notify": True,
    "on_finish": "Não fazer nada",
    "parallel": 1,
    "sound": True,
    "loudnorm": False,
    "tray": False,
}

# quantos downloads podem rodar ao mesmo tempo (o valor fica no JSON como número)
PARALLEL_LABELS = {1: "1 por vez", 2: "2 ao mesmo tempo", 3: "3 ao mesmo tempo"}

# o que fazer quando a fila termina (o valor fica no JSON como o rótulo, igual ao tema)
ON_FINISH = ("Não fazer nada", "Desligar o computador", "Suspender")
POWER_ACTIONS = {"Desligar o computador": "shutdown", "Suspender": "sleep"}
POWER_DELAY = 60  # segundos para cancelar antes de desligar/suspender

# ---------------------------------------------------------------- paleta (claro, escuro)
# Vermelho, branco e preto (as cores do próprio yt-dlp). Para mudar o visual, mexa só aqui.
BG = ("#f4f4f5", "#0f0f10")
SIDEBAR = ("#ffffff", "#151516")
CARD = ("#ffffff", "#1b1b1d")
BORDER = ("#e4e4e7", "#2c2c30")
FIELD = ("#f4f4f5", "#0f0f10")
TXT = ("#0f0f10", "#f5f5f5")
MUTED = ("#6b6b72", "#a1a1aa")
ACCENT = ("#d62828", "#ef4444")      # vermelho principal
ACCENT_H = ("#b91c1c", "#dc2626")    # vermelho ao passar o mouse
SOFT = ("#f0f0f2", "#27272b")        # botões secundários
SOFT_H = ("#e4e4e8", "#34343a")
SEL = ("#fbd3d3", "#5c1a1a")         # item selecionado (abas, botões segmentados)
SEL_H = ("#f7bcbc", "#712020")
DONE = TXT                           # item concluído: texto normal (preto/branco), sem verde, para manter a paleta
RED = ("#b91c1c", "#f87171")         # texto de erro

# espaçamento e largura do conteúdo: em telas grandes nada estica de ponta a ponta
PAD_PAGE = 28                        # margem lateral das páginas
MAX_CONTENT = 1120                   # largura máxima do conteúdo (centralizado)
TAB_H_AUDIO = 356                    # aba "Formato e áudio" com a lista de faixas
TAB_H_SEM_AUDIO = 250                # aba sem a lista (só aparece quando há mais de uma faixa)


# ---------------------------------------------------------------- utilidades
def load_settings():
    cfg = dict(DEFAULT_CFG)
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            cfg.update({k: v for k, v in json.load(f).items() if k in DEFAULT_CFG})
    except Exception:
        pass
    return cfg


def save_settings(cfg):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def fmt_dur(seconds):
    if not seconds and seconds != 0:
        return ""
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_size(n):
    """Bytes -> texto legível em português (ex.: 1,2 GB)."""
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024
    return "—"


def short(text, limit=95):
    text = (text or "").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def parse_time(text):
    """'90', '1:30', '01:02:03.5' -> segundos (float). Vazio -> None."""
    text = (text or "").strip()
    if not text:
        return None
    parts = text.replace(",", ".").split(":")
    if len(parts) > 3:
        raise ValueError(text)
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    if total < 0:
        raise ValueError(text)
    return total


def exe_dir():
    if FROZEN:
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def find_tool(name):
    exe = name + (".exe" if IS_WIN else "")
    for folder in (exe_dir(), BIN_DIR):
        path = os.path.join(folder, exe)
        if os.path.isfile(path):
            return path
    return shutil.which(name)


def ffmpeg_location():
    path = find_tool("ffmpeg")
    return os.path.dirname(path) if path else None


def detect_js_runtime():
    for name in ("deno", "node", "bun", "quickjs"):
        path = find_tool(name)
        if path:
            return name, path
    return None


WHATSAPP_EXTS = (".mp4", ".m4v", ".mov")
WHATSAPP_PIX_FMTS = ("yuv420p", "yuvj420p")

FACEBOOK_URLS = re.compile(r"(?:facebook\.com|fb\.watch|fb\.me)/", re.I)
IMPERSONATE_ERRORS = re.compile(
    r"cannot parse data|unable to (extract|download webpage|parse)|failed to parse json|"
    r"http error 403|forbidden|empty media response",
    re.I,
)


def impersonate_target():
    """Navegador que o yt-dlp pode imitar (precisa do curl_cffi); None se não der."""
    try:
        import curl_cffi  # noqa: F401
        from yt_dlp.networking.impersonate import ImpersonateTarget
        return ImpersonateTarget.from_str("firefox")
    except Exception:  # noqa: BLE001
        return None


def needs_impersonate_retry(url, error):
    """O Facebook recusa muitos vídeos sem que o yt-dlp se passe por navegador (issue 17906)."""
    return bool(FACEBOOK_URLS.search(str(url or ""))) and bool(IMPERSONATE_ERRORS.search(str(error or "")))


def _no_window():
    """Impede que o ffmpeg/ffprobe abram uma janela de console no Windows."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WIN else {}


def probe_media_streams(path, ffprobe=None):
    """Faixas (streams) do arquivo segundo o ffprobe; None se não der para conferir."""
    exe = ffprobe or find_tool("ffprobe")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "-v", "error", "-show_streams", "-of", "json", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, **_no_window(),
        )
        if out.returncode != 0:
            return None
        return json.loads(out.stdout or "{}").get("streams") or []
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def split_ratelimit(base, n):
    """Fatia do limite total para cada download simultâneo (0 = sem limite)."""
    return max(1, int(base / max(1, int(n)))) if base else 0


def probe_duration(path, ffprobe=None):
    """Duração do arquivo em segundos; 0 quando não dá para saber."""
    exe = ffprobe or find_tool("ffprobe")
    if not exe:
        return 0.0
    try:
        out = subprocess.run(
            [exe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
            capture_output=True, text=True, timeout=60, **_no_window(),
        )
        return float((out.stdout or "").strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def _primary_video(streams):
    for s in streams or []:
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic"):
            return s
    return None


def _aac_lc(stream):
    return (stream.get("codec_name") or "").lower() == "aac" and (stream.get("profile") or "LC").upper() == "LC"


def whatsapp_problem(streams):
    """O que impede o arquivo de ser aceito no WhatsApp; None quando já é H.264/AAC."""
    video = _primary_video(streams)
    if video is None:
        return None
    problems = []
    vcodec = (video.get("codec_name") or "").lower()
    if vcodec != "h264" or (video.get("pix_fmt") or "").lower() not in WHATSAPP_PIX_FMTS:
        problems.append("vídeo " + (vcodec or "desconhecido"))
    audio = [s for s in streams or [] if s.get("codec_type") == "audio"]
    if not audio:
        problems.append("sem áudio")
    elif not all(_aac_lc(s) for s in audio):
        names = ", ".join(sorted({(s.get("codec_name") or "?").upper() for s in audio}))
        problems.append("áudio " + names)
    return ", ".join(problems) or None


def make_whatsapp_compatible(path, ffmpeg=None, ffprobe=None, log=None, should_stop=None, progress=None):
    """Deixa o vídeo no padrão que o WhatsApp aceita: MP4 H.264 (yuv420p) + AAC-LC.

    Só mexe no arquivo quando precisa (HEVC/VP9/AV1, áudio diferente de AAC-LC ou
    nenhuma faixa de áudio). Devolve (mudou, mensagem). Chama progress(fração) durante
    a conversão, para a tela não ficar só em "Processando…"."
    """
    streams = probe_media_streams(path, ffprobe)
    if streams is None:
        return False, "Não foi possível conferir as faixas do vídeo (ffprobe indisponível)."
    problem = whatsapp_problem(streams)
    if not problem:
        return False, ""
    exe = ffmpeg or find_tool("ffmpeg")
    if not exe:
        return False, "O ffmpeg não foi encontrado; o vídeo ficou no formato original."

    video = _primary_video(streams)
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    video_ok = (video.get("codec_name") or "").lower() == "h264" and (video.get("pix_fmt") or "").lower() in WHATSAPP_PIX_FMTS
    audio_ok = bool(audio) and all(_aac_lc(s) for s in audio)

    args = [exe, "-y", "-hide_banner", "-loglevel", "error", "-progress", "pipe:1", "-nostats", "-i", path]
    if not audio:  # vídeo mudo: acrescenta uma faixa silenciosa, senão o WhatsApp recusa
        args += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    args += ["-map", f"0:{int(video.get('index', 0))}"]
    args += ["-map", "0:a?"] if audio else ["-map", "1:a:0"]
    if any(s.get("codec_type") == "subtitle" for s in streams):
        args += ["-map", "0:s?", "-c:s", "copy"]
    args += ["-map_metadata", "0", "-map_chapters", "0"]
    if video_ok:
        args += ["-c:v", "copy"]
    else:
        args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-profile:v", "high"]
    args += ["-c:a", "copy"] if audio_ok else ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
    if not audio:
        args += ["-shortest"]
    args += ["-movflags", "+faststart"]

    fd, tmp = tempfile.mkstemp(prefix=".vibegrap-", suffix=".mp4", dir=os.path.dirname(path) or ".")
    os.close(fd)
    args.append(tmp)
    if log:
        log(f"Preparando o vídeo para o WhatsApp ({problem}): convertendo para H.264/AAC…")
    dur = probe_duration(path, ffprobe) if progress else 0.0
    err = b""
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_no_window())

        def ler_progresso():
            try:
                for line in iter(proc.stdout.readline, b""):
                    if not progress or not dur:
                        continue
                    line = line.strip()
                    if line.startswith(b"out_time_us="):
                        try:
                            us = int(line.split(b"=", 1)[1])
                        except ValueError:
                            continue
                        progress(min(1.0, max(0.0, us / 1_000_000 / dur)))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=ler_progresso, daemon=True).start()
        while proc.poll() is None:
            if should_stop and should_stop():
                proc.kill()
                break
            time.sleep(0.25)
        try:
            err = proc.stderr.read() if proc.stderr else b""
        except Exception:  # noqa: BLE001
            err = b""
        proc.wait()
        try:
            proc.stdout.close()
        except Exception:  # noqa: BLE001
            pass
        if should_stop and should_stop():
            raise Cancelado()
        if proc.returncode != 0:
            detail = short((err or b"").decode("utf-8", "replace").strip(), 300)
            return False, "Não foi possível converter o vídeo para o formato do WhatsApp." + ((" " + detail) if detail else "")
        os.replace(tmp, path)
        tmp = ""
        return True, "Vídeo salvo em MP4 H.264/AAC (o formato que o WhatsApp aceita)."
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def convert_local_to_mp4(path):
    """Converte um arquivo local para MP4 H.264/AAC. Devolve (destino, mensagem de erro)."""
    exe = find_tool("ffmpeg")
    if not exe:
        return None, "O ffmpeg não foi encontrado."
    base, _ext = os.path.splitext(path)
    dest = base + ".mp4"
    if os.path.abspath(dest) == os.path.abspath(path):
        dest = base + "-convertido.mp4"
    args = [exe, "-y", "-hide_banner", "-loglevel", "error", "-i", path,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", dest]
    try:
        proc = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **_no_window())
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)
    if proc.returncode != 0:
        detail = short((proc.stderr or b"").decode("utf-8", "replace").strip(), 200)
        return None, "Não foi possível converter." + ((" " + detail) if detail else "")
    return dest, ""


def build_format(mode, height, exact_langs, lang_prefix, can_merge=True):
    """Monta a string de formato do yt-dlp. Retorna (formato, várias_faixas_de_áudio)."""
    h = f"[height<={height}]" if height else ""
    if exact_langs:
        audio = [f"ba[language={lang}]" for lang in exact_langs]
    elif lang_prefix:
        audio = [f"ba[language^={lang_prefix}]"]
    else:
        audio = []

    if mode == "audio":
        if audio:
            return f"{audio[0]}/ba/b", False
        return "ba/b", False

    if not can_merge:  # sem ffmpeg: só formatos que já vêm com vídeo+áudio
        return f"b{h}/b", False

    v = f"bv*{h}"
    if audio:
        joined = "+".join(audio)
        return f"{v}+{joined}/{v}+ba/b{h}/b", len(audio) > 1
    return f"{v}+ba/b{h}/b", False


class _Silent:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def estimate_size(info, fmt, multi, duration_factor=1.0):
    """Tamanho estimado (bytes) do formato escolhido, ou None se não der para saber."""
    try:
        formats = [dict(f) for f in (info.get("formats") or [])]
        if not formats:
            return None
        ydl = yt_dlp.YoutubeDL(
            {"quiet": True, "no_warnings": True, "logger": _Silent(), "format": fmt, "allow_multiple_audio_streams": multi}
        )
        selector = ydl.build_format_selector(fmt)
        incomplete = all(f.get("vcodec") != "none" and f.get("acodec") == "none" for f in formats) or all(
            f.get("vcodec") == "none" and f.get("acodec") != "none" for f in formats
        )
        chosen = next(iter(selector({"formats": formats, "incomplete_formats": incomplete})), None)
        if not chosen:
            return None
        total = 0.0
        for part in chosen.get("requested_formats") or [chosen]:
            size = part.get("filesize") or part.get("filesize_approx")
            if not size and part.get("tbr") and info.get("duration"):
                size = part["tbr"] * 1000 / 8 * info["duration"]
            if not size:
                return None
            total += size
        return int(total * duration_factor)
    except Exception:
        return None


def download_file(url, dest, progress=None):
    req = urllib.request.Request(url, headers={"User-Agent": "VibeGrap"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            out.write(chunk)
            got += len(chunk)
            if progress and total:
                progress(got / total * 100)


def parse_version(text):
    """'v2.1.0' -> (2, 1, 0). Ignora sufixos como '-beta'."""
    nums = re.findall(r"\d+", str(text).split("-")[0].split("+")[0])
    return tuple(int(n) for n in nums[:4]) or (0,)


def is_newer(latest, current):
    a, b = list(parse_version(latest)), list(parse_version(current))
    n = max(len(a), len(b))
    a += [0] * (n - len(a))
    b += [0] * (n - len(b))
    return a > b


REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def fetch_latest_release(repo, api=None, timeout=15, base=None):
    """Consulta a última Release do repositório no GitHub."""
    base = APP_BASE if base is None else base
    if not REPO_RE.match(repo or ""):
        raise ValueError("Repositório inválido: " + repr(repo))
    api = api or UPDATE_API
    req = urllib.request.Request(
        f"{api}/repos/{repo}/releases/latest",
        headers={"User-Agent": "vibegrap-updater", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    tag = data.get("tag_name") or ""
    assets = data.get("assets") or []
    asset = next((a for a in assets if str(a.get("name", "")).lower().endswith("setup.exe")), None)
    by_name = {str(a.get("name", "")): a for a in assets}
    patch_name = f"VibeGrap-App-{base}.zip" if re.fullmatch(r"[0-9a-f]{6,64}", base or "") else None
    patch = by_name.get(patch_name) if patch_name else None
    patch_sha = by_name.get(patch_name + ".sha256") if patch else None
    has_patch = bool(patch and patch_sha)
    return {
        "patch_url": patch.get("browser_download_url") if has_patch else None,
        "patch_size": patch.get("size") if has_patch else None,
        "patch_sha_url": patch_sha.get("browser_download_url") if has_patch else None,
        "tag": tag,
        "version": tag.lstrip("vV"),
        "notes": (data.get("body") or "").strip(),
        "page": data.get("html_url") or f"https://github.com/{repo}/releases",
        "asset_url": asset.get("browser_download_url") if asset else None,
        "asset_size": asset.get("size") if asset else None,
        "repo": repo,
    }


def asset_url_ok(url, repo, api=None):
    """Só aceita baixar o instalador do próprio repositório (ou da API do GitHub)."""
    api = api or UPDATE_API
    return bool(url) and (url.startswith(f"https://github.com/{repo}/releases/download/") or url.startswith(api + "/"))


def download_update(info, dest, progress=None):
    if not asset_url_ok(info.get("asset_url"), info.get("repo", UPDATE_REPO)):
        raise RuntimeError("Endereço do instalador não é confiável.")
    download_file(info["asset_url"], dest, progress)
    size = info.get("asset_size")
    if size and os.path.getsize(dest) != size:
        os.remove(dest)
        raise RuntimeError("O instalador baixado está incompleto. Tente de novo.")
    return dest


# ---------------------------------------------------------------- atualização leve (só o VibeGrap.exe + assets)
def can_write_dir(folder):
    try:
        with tempfile.NamedTemporaryFile(dir=folder):
            return True
    except OSError:
        return False


def pick_update_mode(info, frozen=None, win=None, app_dir=None):
    """'patch' (pacote leve), 'installer' (instalador completo) ou 'page' (abrir o navegador)."""
    frozen = FROZEN if frozen is None else frozen
    win = IS_WIN if win is None else win
    if not (frozen and win):
        return "page"
    if info.get("patch_url") and info.get("patch_sha_url") and can_write_dir(app_dir or exe_dir()):
        return "patch"
    return "installer" if info.get("asset_url") else "page"


def download_patch(info, dest, progress=None):
    """Baixa o pacote leve e confere o tamanho e o SHA-256 publicado junto na Release."""
    repo = info.get("repo", UPDATE_REPO)
    if not (asset_url_ok(info.get("patch_url"), repo) and asset_url_ok(info.get("patch_sha_url"), repo)):
        raise RuntimeError("Endereço da atualização não é confiável.")
    req = urllib.request.Request(info["patch_sha_url"], headers={"User-Agent": "VibeGrap"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = resp.read(512).decode("ascii", "replace")
    m = re.match(r"\s*([0-9a-fA-F]{64})", text)
    if not m:
        raise RuntimeError("Hash da atualização ausente ou inválido.")
    download_file(info["patch_url"], dest, progress)
    size = info.get("patch_size")
    if (size and os.path.getsize(dest) != size) or sha256_file(dest) != m.group(1).lower():
        os.remove(dest)
        raise RuntimeError("A atualização baixada não confere (tamanho ou hash). Nada foi instalado.")
    return dest


def extract_patch(zip_path, stage_dir):
    """Extrai o pacote leve numa pasta temporária, aceitando só os arquivos esperados."""
    if os.path.isdir(stage_dir):
        shutil.rmtree(stage_dir)
    os.makedirs(stage_dir)
    with zipfile.ZipFile(zip_path) as z:
        members, total = [], 0
        for i in z.infolist():
            if i.is_dir():
                continue
            name = i.filename.replace("\\", "/")
            parts = name.split("/")
            if name.startswith("/") or ".." in parts or ":" in name or not (name in PATCH_FILES or name.startswith(PATCH_DIR)):
                raise RuntimeError("Arquivo inesperado no pacote de atualização: " + name)
            total += i.file_size
            members.append((i, name))
        if total > PATCH_MAX_BYTES or not any(n == PATCH_FILES[0] for _, n in members):
            raise RuntimeError("Pacote de atualização inválido.")
        for i, name in members:
            dest = os.path.join(stage_dir, *name.split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with z.open(i) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
    with open(os.path.join(stage_dir, PATCH_FILES[0]), "rb") as f:
        if f.read(2) != b"MZ":
            raise RuntimeError("O VibeGrap.exe do pacote não é um executável válido.")
    return stage_dir


def apply_patch(stage, app_dir, exe_name="VibeGrap.exe"):
    """Troca o .exe e os assets. O Windows deixa RENOMEAR um .exe em uso (mas não apagar): o antigo vira
    .old e é apagado na próxima abertura. Qualquer falha desfaz tudo e devolve o programa como estava."""
    exe = os.path.join(app_dir, exe_name)
    old = exe + ".old"
    assets_dst = os.path.join(app_dir, *PATCH_DIR.strip("/").split("/"))
    backup = stage.rstrip("/\\") + "_rollback"
    if os.path.exists(old):
        os.remove(old)
    if os.path.isdir(backup):
        shutil.rmtree(backup)
    if os.path.isdir(assets_dst):
        shutil.copytree(assets_dst, backup)
    os.replace(exe, old)
    try:
        shutil.copy2(os.path.join(stage, PATCH_FILES[0]), exe)
        assets_src = os.path.join(stage, *PATCH_DIR.strip("/").split("/"))
        if os.path.isdir(assets_src):
            shutil.copytree(assets_src, assets_dst, dirs_exist_ok=True)
        for extra in PATCH_FILES[1:]:
            if os.path.isfile(os.path.join(stage, extra)):
                try:
                    shutil.copy2(os.path.join(stage, extra), os.path.join(app_dir, extra))
                except OSError:
                    pass  # licença não é crítica
    except Exception:
        try:
            if os.path.exists(exe):
                os.remove(exe)
        except OSError:
            pass
        os.replace(old, exe)
        if os.path.isdir(backup):
            shutil.copytree(backup, assets_dst, dirs_exist_ok=True)
        raise
    shutil.rmtree(backup, ignore_errors=True)
    return exe


def cleanup_after_patch():
    """Apaga restos de uma atualização leve anterior (o .exe antigo e a pasta temporária)."""
    try:
        if FROZEN:
            old = sys.executable + ".old"
            if os.path.exists(old):
                os.remove(old)
        shutil.rmtree(os.path.join(tempfile.gettempdir(), "vibegrap-update"), ignore_errors=True)
    except OSError:
        pass


def relaunch_app(exe, app_dir):
    env = {k: v for k, v in os.environ.items() if not k.startswith("_PYI") and k != "_MEIPASS2"}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # o novo processo não herda o estado do antigo
    flags = (0x00000008 | 0x00000200) if IS_WIN else 0  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([exe], cwd=app_dir, env=env, creationflags=flags, close_fds=True)


def parse_item_ranges(text, total):
    """Lê '1-10, 15, 20-' e devolve (itens ordenados, problemas). Aceita 1-10, 1:10, 5- (até o fim) e -3 (do início)."""
    text = re.sub(r"\s*([-:–])\s*", r"\1", (text or "").strip())
    picked, problems = set(), []
    for tok in filter(None, re.split(r"[,;\s]+", text)):
        m = re.fullmatch(r"(\d*)[-:–](\d*)", tok)
        if m and (m.group(1) or m.group(2)):
            a = int(m.group(1)) if m.group(1) else 1
            b = int(m.group(2)) if m.group(2) else total
        elif tok.isdigit():
            a = b = int(tok)
        else:
            problems.append(f"“{tok}” não é um item nem um intervalo")
            continue
        if a > b:
            a, b = b, a
        if a < 1 or a > total:
            problems.append(f"“{tok}” está fora da playlist (1 a {total})")
            continue
        picked.update(range(a, min(b, total) + 1))
    return sorted(picked), problems


def compress_items(nums):
    """[1,2,3,5,7,8] -> '1-3,5,7-8' (formato do --playlist-items do yt-dlp)."""
    out, nums = [], sorted(set(nums))
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return ",".join(out)


def trimmed_logo(path):
    """Abre o logo e corta a margem vazia, para ele aparecer grande e sem distorção."""
    img = Image.open(path).convert("RGBA")
    box = img.convert("L").point(lambda v: 255 if v > 40 else 0).getbbox()
    return img.crop(box) if box else img


def extract_from_zip(zip_path, wanted, require_bin_dir=False):
    """Extrai arquivos pelo nome base (evita 'zip slip'). Retorna os nomes extraídos."""
    found = []
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            base = os.path.basename(name).lower()
            norm = name.replace("\\", "/")
            if base in wanted and (not require_bin_dir or "/bin/" in norm):
                with z.open(name) as src, open(os.path.join(BIN_DIR, base), "wb") as dst:
                    shutil.copyfileobj(src, dst)
                found.append(base)
    return found


# ---------------------------------------------------------------- erros em português
# (padrão no texto do erro, mensagem para o usuário). A primeira regra que combinar vence.
ERROR_RULES = [
    (r"decrypt with dpapi|app[- ]bound encryption",
     "Não consegui ler os cookies desse navegador: o Chrome, o Brave e o Edge protegem os cookies com uma "
     "criptografia (DPAPI) que o yt-dlp não abre. Exporte os cookies num arquivo cookies.txt e escolha em "
     "Configurações → “ou arquivo cookies.txt”."),
    (r"could not copy chrome cookie database",
     "O navegador estava aberto e travou o arquivo de cookies. Feche o navegador e tente de novo, ou use um arquivo cookies.txt."),
    (r"not a bot|confirm you.re not a bot",
     "O YouTube pediu uma verificação anti-robô. Em Configurações, escolha o navegador em “Cookies do navegador” "
     "(onde você está logado) e atualize o yt-dlp em Ferramentas."),
    (r"confirm your age|age[- ]restricted|inappropriate for some users",
     "Vídeo com restrição de idade. Em Configurações, escolha o navegador onde você está logado em “Cookies do navegador”."),
    (r"private video|this video is private",
     "Este vídeo é privado. Se ele é seu, escolha o navegador logado em Configurações → Cookies do navegador."),
    (r"members[- ]only|join this channel|available to this channel.s members",
     "Vídeo exclusivo para membros do canal. Use os cookies do navegador onde você é membro (Configurações)."),
    (r"copyright",
     "O vídeo foi bloqueado por direitos autorais e não pode ser baixado."),
    (r"not available in your country|blocked it in your country|geo[- ]?restrict|not made this video available in your country",
     "Este vídeo não está disponível na sua região. Um proxy/VPN (Configurações → Proxy) pode ajudar."),
    (r"premieres? in|will begin in|live event will begin|this live event",
     "A transmissão/estreia ainda não começou. Tente de novo mais tarde."),
    (r"video unavailable|this video is (not available|unavailable)|has been removed|no longer available|account.*terminated|does not exist",
     "O vídeo está indisponível ou foi removido."),
    (r"sign in|log ?in required|login required|logged[ -]?in|web client only works|requires authentication|rate-limit reached",
     "O site exige login para este conteúdo. Escolha o navegador logado em Configurações → Cookies do navegador "
     "(ou use um arquivo cookies.txt)."),
    (r"unsupported url",
     "Esse link não é suportado. Confira se é o endereço completo de um vídeo."),
    (r"requested format is not available",
     "A qualidade escolhida não existe para este vídeo. Experimente “Melhor disponível”."),
    (r"http error 429|too many requests",
     "O site limitou as requisições (muitos pedidos seguidos). Espere alguns minutos e tente de novo."),
    (r"http error 403|forbidden",
     "O site recusou o acesso (403). Se você usa VPN/proxy, tente sem; atualize o yt-dlp em Ferramentas ou use os cookies do navegador."),
    (r"http error 404|404 not found",
     "O endereço não foi encontrado (404). Confira o link."),
    (r"no space left|not enough space|errno 28|disk full",
     "O disco está cheio. Libere espaço ou escolha outra pasta."),
    (r"permission denied|errno 13|access is denied",
     "Sem permissão para gravar nessa pasta. Escolha outra pasta de destino."),
    (r"ffmpeg|ffprobe",
     "O ffmpeg não foi encontrado ou falhou. Abra Ferramentas e use “Baixar / atualizar ffmpeg”."),
    (r"js runtime|javascript runtime|n challenge|signature solving|no video formats found",
     "O YouTube exige um runtime JavaScript. Abra Ferramentas e baixe o Deno; depois atualize o yt-dlp."),
    (r"empty media response|instagram api is not granting access",
     "O Instagram não liberou este post sem login. Em Configurações → Cookies do navegador, escolha o navegador "
     "onde você está logado no Instagram e tente de novo."),
    (r"unable to extract webpage video data|failed to parse json|could not find any video",
     "O site mudou a página e o yt-dlp não conseguiu ler o vídeo. Atualize o yt-dlp em Ferramentas e tente de novo."),
    (r"cannot parse data",
     "O site não deixou o yt-dlp ler o vídeo: pode ser login, restrição de idade ou uma mudança no site "
     "(o Facebook tem feito isso com frequência). Tente de novo com os cookies do navegador em que você está "
     "logado (Configurações) e atualize o yt-dlp em Ferramentas."),
    (r"getaddrinfo|name or service not known|temporary failure in name resolution|network is unreachable|"
     r"timed out|timeout|connection (reset|refused|aborted)|remote end closed|urlopen error|unable to download webpage|"
     r"unable to connect|failed to resolve|ssl",
     "Sem conexão com o site. Verifique sua internet (ou o proxy) e tente de novo."),
]


def clean_error(text):
    """Remove cores do terminal e prefixos técnicos ('ERROR: ', '[youtube] abc:')."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(text or "")).strip()
    text = re.sub(r"^(ERROR:\s*)+", "", text)
    text = re.sub(r"^(?:\[[A-Za-z][\w:.-]*\]\s*(?:[\w-]+:\s+)?)+", "", text).strip()
    return text


# Parâmetros que só servem para rastrear quem compartilhou o link (nunca identificam o vídeo).
JUNK_URL_PARAMS = frozenset((
    "fbclid", "mibextid", "si", "igsh", "igshid", "is_from_webapp", "sender_device", "web_id",
    "ref_src", "ref_url", "ref_tag", "share_source", "share_medium", "tt_from",
    "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
))


def normalize_url(text):
    """Arruma o link colado: extrai o endereço de um texto maior, tira pontuação colada
    e parâmetros de rastreamento (fbclid, mibextid, utm_*, “si”, compartilhado pelo app...)."""
    m = re.search(r"https?://\S+", str(text or ""))
    url = (m.group(0) if m else str(text or "")).strip("\"'<>“”‘’«»").rstrip(".,;:!?)]}…")
    parts = re.match(r"^(https?://[^?#]+)(\?[^#]*)?(#.*)?$", url, re.I)
    if parts:
        base, query, frag = parts.group(1), parts.group(2) or "", parts.group(3) or ""
        keep = [kv for kv in query[1:].split("&") if kv and kv.split("=", 1)[0].lower() not in JUNK_URL_PARAMS]
        url = base + (("?" + "&".join(keep)) if keep else "") + frag
    return url


COOKIE_ERROR = re.compile(
    r"decrypt with dpapi|app[- ]bound encryption|could not copy chrome cookie database", re.I)

COOKIE_HELP = (
    "Como resolver: o Chrome, o Brave e o Edge (versões novas) guardam os cookies com uma proteção "
    "(DPAPI) que o yt-dlp não consegue abrir.\n\n"
    "1) Instale a extensão “Get cookies.txt LOCALLY” no navegador e exporte os cookies do YouTube.\n"
    "2) Em Configurações → “ou arquivo cookies.txt”, escolha o arquivo exportado.\n\n"
    "Alternativa: em “Cookies do navegador”, use o Firefox logado no YouTube."
)


def cookie_error(text):
    """Erro de leitura dos cookies do navegador (não é falta de login)."""
    return bool(COOKIE_ERROR.search(str(text or "")))


def friendly_error(text):
    """Traduz erros comuns do yt-dlp para uma frase clara em português."""
    raw = clean_error(text)
    for pattern, message in ERROR_RULES:
        if re.search(pattern, raw, re.I):
            return message
    return short(raw, 220) if raw else "Falhou por um motivo desconhecido. Veja o Registro."


# ---------------------------------------------------------------- ajuda de cookies
# (tipo, texto) para o navegador escolhido em Configurações: se o yt-dlp consegue ler
# os cookies dele. Chrome, Edge e Brave novos usam uma criptografia (DPAPI) que ele abre.
DPAPI_BROWSERS = ("chrome", "edge", "brave")
CHROMIUM_BROWSERS = ("opera", "vivaldi", "chromium")

COOKIES_EXT_CHROME = "https://chromewebstore.google.com/detail/get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc"
COOKIES_EXT_FIREFOX = "https://addons.mozilla.org/firefox/addon/get-cookiestxt-locally"

COOKIE_STEPS = (
    "Como dar ao programa os cookies de um site (YouTube, Facebook, Instagram...):\n\n"
    "1) Instale a extensão “Get cookies.txt LOCALLY” no navegador em que você está logado "
    "(os botões abaixo abrem a página da extensão).\n"
    "2) Abra o site e faça login normalmente.\n"
    "3) Clique no ícone da extensão e escolha Export: baixa um arquivo cookies.txt.\n"
    "4) Aqui no VibeGrap: Configurações → “ou arquivo cookies.txt” → “Escolher…” e selecione o arquivo.\n"
    "5) Clique em “Testar acesso ao site…” e teste o link que falhou.\n\n"
    "Alternativa sem extensão: em “Cookies do navegador”, escolha o Firefox logado no site — "
    "ele deixa o yt-dlp ler os cookies direto.\n\n"
    "Atenção: o arquivo cookies.txt dá acesso à sua conta. Guarde só no seu computador, não "
    "compartilhe e apague quando não precisar mais."
)


def browser_cookie_hint(browser):
    """(tipo, texto) — se o navegador escolhido deixa o yt-dlp ler os cookies e o que fazer."""
    name = str(browser or "").strip()
    low = name.lower()
    if low in ("", "nenhum"):
        return ("off", "Sem cookies: só vídeos públicos vão funcionar. Para login ou restrição de idade, "
                       "escolha o navegador onde você está logado ou use um arquivo cookies.txt.")
    if low in ("firefox", "safari"):
        return ("ok", f"{name}: os cookies são lidos direto — funciona para login e restrição de idade.")
    if low in DPAPI_BROWSERS:
        return ("warn", f"{name} (versões novas) protege os cookies com uma criptografia (DPAPI) que o yt-dlp "
                        "pode não abrir. Se der erro de cookies, use o Firefox ou exporte um cookies.txt.")
    if low in CHROMIUM_BROWSERS:
        return ("warn", f"{name} é do Chromium e pode proteger os cookies. Se der erro de cookies, "
                        "use o Firefox ou exporte um cookies.txt.")
    return ("warn", f"Não sei se {name} deixa ler os cookies: se der erro, use o Firefox ou exporte um cookies.txt.")


# ---------------------------------------------------------------- histórico
def load_history(path=None):
    try:
        with open(path or HISTORY_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return [e for e in data if isinstance(e, dict) and e.get("url")] if isinstance(data, list) else []
    except Exception:
        return []


def save_history(entries, path=None):
    try:
        with open(path or HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(entries[:HISTORY_MAX], f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def filter_history(entries, text):
    t = (text or "").strip().lower()
    if not t:
        return list(entries)
    return [e for e in entries if t in (e.get("title", "") + " " + e.get("url", "")).lower()]


# ---------------------------------------------------------------- atualização do yt-dlp
def ytdlp_latest_version(url=None, timeout=15):
    req = urllib.request.Request(url or YTDLP_LATEST_API, headers={"User-Agent": "VibeGrap", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    tag = str(data.get("tag_name") or "").lstrip("vV")
    if not tag:
        raise RuntimeError("Resposta sem número de versão.")
    return tag


def expected_sha256(sums_url=None, name="yt-dlp", timeout=20):
    """Lê o arquivo SHA2-256SUMS oficial e devolve o hash esperado do arquivo 'name'."""
    req = urllib.request.Request(sums_url or YTDLP_SUMS_URL, headers={"User-Agent": "VibeGrap"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        text = resp.read().decode("utf-8", "replace")
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    raise RuntimeError("Não achei o hash oficial do yt-dlp.")


def sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stage_ytdlp_update(progress=None, url=None, sums_url=None, dest=None):
    """Baixa o yt-dlp novo, confere o hash oficial e deixa em 'yt-dlp.new' (entra em uso na próxima abertura)."""
    dest = dest or UPDATE_ZIPAPP + ".new"
    tmp = dest + ".part"
    try:
        want = expected_sha256(sums_url)  # sem o hash oficial, não instala
        download_file(url or YTDLP_ZIPAPP_URL, tmp, progress)
        if sha256_file(tmp) != want:
            raise RuntimeError("O arquivo baixado não confere com o hash oficial. Nada foi instalado.")
        if not zipfile.is_zipfile(tmp) or "yt_dlp/__init__.py" not in zipfile.ZipFile(tmp).namelist():
            raise RuntimeError("Arquivo de atualização inválido.")
        os.replace(tmp, dest)
        return dest
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def open_folder(path):
    if not os.path.isdir(path):
        return
    try:
        if IS_WIN:
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception as exc:  # noqa: BLE001
        messagebox.showerror("Erro", str(exc))


def power_off(kind):
    """Desliga ou suspende o computador. Devolve "" se deu certo, ou a mensagem de erro."""
    if not IS_WIN:
        return "Esta opção só funciona no Windows."
    try:
        if kind == "shutdown":
            subprocess.run(
                ["shutdown", "/s", "/t", "0"],
                check=False, timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        elif ctypes.windll.powrprof.SetSuspendState(0, 1, 0) == 0:
            return "O Windows não aceitou o pedido de suspender."
        return ""
    except Exception as exc:  # noqa: BLE001
        return str(exc)


def play_finish_sound():
    """Som curto de "terminou". Devolve True se tocou pelo sistema (Windows)."""
    try:
        if IS_WIN:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def parse_date_arg(text):
    """Aceita 2026-01-31 ou 20260131. Vazio vira "". Inválido vira None."""
    t = (text or "").strip()
    if not t:
        return ""
    m = re.fullmatch(r"(\d{4})-?(\d{2})-?(\d{2})", t)
    if not m:
        return None
    y, mo, d = m.groups()
    try:
        time.strptime(y + mo + d, "%Y%m%d")
    except ValueError:
        return None
    return y + mo + d


def export_settings_file(cfg, path):
    """Grava as preferências num JSON legível (só as chaves conhecidas)."""
    data = {k: cfg.get(k, DEFAULT_CFG[k]) for k in DEFAULT_CFG}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return path


def read_settings_file(path):
    """Lê um arquivo exportado. Devolve (cfg, erro); só aceita chaves e tipos conhecidos."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:  # noqa: BLE001
        return None, f"Não foi possível ler o arquivo: {exc}"
    if not isinstance(data, dict):
        return None, "O arquivo não parece ser uma configuração do VibeGrap."
    cfg = dict(DEFAULT_CFG)
    for k, v in data.items():
        if k in DEFAULT_CFG and type(v) is type(DEFAULT_CFG[k]):
            cfg[k] = v
    return cfg, ""


CONTEXT_KEYS = (r"Software\Classes\Directory\shell\VibeGrap",
                r"Software\Classes\Directory\Background\shell\VibeGrap")


def context_menu_command(exe, script=None):
    """Comando guardado no registro: abre o programa já com a pasta escolhida."""
    if script:
        return f'"{exe}" "{script}" --folder "%1"'
    return f'"{exe}" --folder "%1"'


def set_context_menu(enable, exe=None, script=None):
    """Adiciona/remove "Baixar com VibeGrap" no menu de contexto de pastas (HKCU)."""
    if not IS_WIN:
        return "Esta opção só funciona no Windows."
    try:
        import winreg
        if enable:
            exe = exe or sys.executable
            cmd = context_menu_command(exe, script)
            for key in CONTEXT_KEYS:
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
                    winreg.SetValueEx(k, None, 0, winreg.REG_SZ, "Baixar com VibeGrap")
                    winreg.SetValueEx(k, "Icon", 0, winreg.REG_SZ, exe)
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + r"\command") as k:
                    winreg.SetValueEx(k, None, 0, winreg.REG_SZ, cmd)
        else:
            for key in CONTEXT_KEYS:
                for sub in ("", r"\command"):
                    try:
                        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key + sub)
                    except FileNotFoundError:
                        pass
        return ""
    except Exception as exc:  # noqa: BLE001
        return str(exc)


def folder_from_argv(argv):
    """Lê --folder "C:\\caminho" (usado pelo menu de contexto do Windows)."""
    for i, arg in enumerate(argv):
        if arg == "--folder" and i + 1 < len(argv):
            path = argv[i + 1]
            return path if os.path.isdir(path) else None
    return None


class TrayIcon:
    """Ícone na bandeja do Windows: clique abre o programa; menu com Abrir e Sair."""

    WM_TRAY = 0x8001
    WM_CLOSE, WM_DESTROY, WM_COMMAND = 0x0010, 0x0002, 0x0111
    WM_LBUTTONUP, WM_RBUTTONUP = 0x0202, 0x0205

    def __init__(self, icon_path, tooltip, on_open, on_quit):
        self._icon_path = icon_path or ""
        self._tooltip = (tooltip or "VibeGrap")[:120]
        self._on_open = on_open
        self._on_quit = on_quit
        self._hwnd = None
        self._wndproc = None
        self._ready = threading.Event()
        self.error = ""
        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(5)

    def ok(self):
        return bool(self._hwnd)

    def stop(self):
        hwnd, self._hwnd = self._hwnd, None
        try:
            if hwnd:
                ctypes.windll.user32.PostMessageW(hwnd, self.WM_CLOSE, 0, 0)
        except Exception:  # noqa: BLE001
            pass

    def _run(self):
        try:
            self._win32()
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
        finally:
            self._ready.set()

    def _safe(self, fn):
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass

    def _win32(self):
        HWND, UINT, WPARAM, LPARAM = ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t
        LRESULT = ctypes.c_ssize_t
        user32, kernel32, shell32 = ctypes.windll.user32, ctypes.windll.kernel32, ctypes.windll.shell32
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, UINT, WPARAM, LPARAM)

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class MSG(ctypes.Structure):
            _fields_ = [("hwnd", HWND), ("message", UINT), ("wParam", WPARAM), ("lParam", LPARAM),
                        ("time", ctypes.c_ulong), ("pt", POINT), ("lPrivate", ctypes.c_ulong)]

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", ctypes.c_void_p), ("hIcon", ctypes.c_void_p),
                        ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
                        ("lpszMenuName", ctypes.c_wchar_p), ("lpszClassName", ctypes.c_wchar_p)]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_ulong), ("hWnd", HWND), ("uID", UINT), ("uFlags", UINT),
                        ("uCallbackMessage", UINT), ("hIcon", ctypes.c_void_p),
                        ("szTip", ctypes.c_wchar * 128), ("dwState", ctypes.c_ulong),
                        ("dwStateMask", ctypes.c_ulong), ("szInfo", ctypes.c_wchar * 256),
                        ("uVersion", UINT), ("szInfoTitle", ctypes.c_wchar * 64),
                        ("dwInfoFlags", ctypes.c_ulong), ("guidItem", ctypes.c_ubyte * 16),
                        ("hBalloonIcon", ctypes.c_void_p)]

        user32.CreateWindowExW.restype = HWND
        user32.CreateWindowExW.argtypes = [ctypes.c_ulong, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                          HWND, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        user32.CreatePopupMenu.restype = ctypes.c_void_p
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, UINT, ctypes.c_int, ctypes.c_int, UINT]
        user32.LoadIconW.restype = ctypes.c_void_p
        user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.DefWindowProcW.restype = LRESULT
        user32.DefWindowProcW.argtypes = [HWND, UINT, WPARAM, LPARAM]
        user32.DestroyWindow.argtypes = [HWND]
        user32.PostMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
        user32.SetForegroundWindow.argtypes = [HWND]
        user32.GetCursorPos.argtypes = [ctypes.c_void_p]
        user32.AppendMenuW.argtypes = [ctypes.c_void_p, UINT, WPARAM, ctypes.c_wchar_p]
        user32.TrackPopupMenu.argtypes = [ctypes.c_void_p, UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                          HWND, ctypes.c_void_p]
        user32.RegisterClassW.argtypes = [ctypes.c_void_p]
        user32.GetMessageW.argtypes = [ctypes.c_void_p, HWND, UINT, UINT]
        user32.TranslateMessage.argtypes = [ctypes.c_void_p]
        user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
        user32.DestroyMenu.argtypes = [ctypes.c_void_p]
        shell32.Shell_NotifyIconW.argtypes = [ctypes.c_ulong, ctypes.c_void_p]
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]

        nid = NOTIFYICONDATAW()

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == self.WM_TRAY:
                if lparam == self.WM_LBUTTONUP:
                    self._safe(self._on_open)
                elif lparam == self.WM_RBUTTONUP:
                    menu = user32.CreatePopupMenu()
                    cmd = 0
                    try:
                        user32.AppendMenuW(menu, 0, 1, ctypes.c_wchar_p("Abrir o VibeGrap"))
                        user32.AppendMenuW(menu, 0, 2, ctypes.c_wchar_p("Sair"))
                        pt = POINT()
                        user32.GetCursorPos(ctypes.byref(pt))
                        user32.SetForegroundWindow(hwnd)
                        cmd = user32.TrackPopupMenu(menu, 0x0100, pt.x, pt.y, 0, hwnd, None)
                    finally:
                        user32.DestroyMenu(menu)
                    if cmd == 1:
                        self._safe(self._on_open)
                    elif cmd == 2:
                        self._safe(self._on_quit)
                return 0
            if msg == self.WM_COMMAND:
                cmd = wparam & 0xFFFF
                if cmd == 1:
                    self._safe(self._on_open)
                elif cmd == 2:
                    self._safe(self._on_quit)
                return 0
            if msg == self.WM_CLOSE:
                shell32.Shell_NotifyIconW(2, ctypes.byref(nid))
                user32.DestroyWindow(hwnd)
                return 0
            if msg == self.WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc = WNDPROC(wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = ctypes.c_wchar_p("VibeGrapTray")
        if not user32.RegisterClassW(ctypes.byref(wc)) and kernel32.GetLastError() != 1410:
            raise OSError(f"RegisterClassW falhou ({kernel32.GetLastError()})")
        hwnd = user32.CreateWindowExW(
            0, ctypes.c_wchar_p("VibeGrapTray"), ctypes.c_wchar_p("VibeGrap"), 0,
            0, 0, 0, 0, None, None, hinst, None,
        )
        if not hwnd:
            raise OSError("CreateWindowExW falhou")
        self._hwnd = hwnd
        hicon = 0
        if self._icon_path and os.path.isfile(self._icon_path):
            hicon = user32.LoadImageW(None, ctypes.c_wchar_p(self._icon_path), 1, 0, 0, 0x10 | 0x40)
        if not hicon:
            hicon = user32.LoadIconW(None, ctypes.c_void_p(32512))
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = 0x1 | 0x2 | 0x4
        nid.uCallbackMessage = self.WM_TRAY
        nid.hIcon = hicon
        nid.szTip = self._tooltip
        if not shell32.Shell_NotifyIconW(0, ctypes.byref(nid)):
            raise OSError("Shell_NotifyIconW falhou")
        self._ready.set()
        msg = MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


class Cancelado(yt_dlp.utils.DownloadCancelled):
    """Cancelamento pedido pelo usuário.

    Herda de DownloadCancelled porque o yt-dlp trata essa exceção de forma especial:
    interrompe na hora, em vez de tratá-la como erro de rede e tentar de novo."""


class CompatMP4PP(yt_dlp.postprocessor.PostProcessor):
    """Depois do download, garante um MP4 H.264/AAC (o formato que o WhatsApp aceita)."""

    def __init__(self, downloader=None, should_stop=None, on_progress=None):
        super().__init__(downloader)
        self._should_stop = should_stop
        self._on_progress = on_progress

    def run(self, info):
        path = info.get("filepath") or ""
        if not path.lower().endswith(WHATSAPP_EXTS) or not os.path.isfile(path):
            return [], info
        try:
            changed, msg = make_whatsapp_compatible(
                path, log=self.to_screen, should_stop=self._should_stop, progress=self._on_progress
            )
        except Cancelado:
            raise
        except Exception as exc:  # noqa: BLE001
            self.report_warning(f"Não foi possível preparar o vídeo para o WhatsApp: {exc}")
            return [], info
        if changed:
            self.to_screen(msg)
        elif msg:
            self.report_warning(msg)
        return [], info


class QLogger:
    """Envia as mensagens do yt-dlp para a página de registro."""

    def __init__(self, q):
        self.q = q

    def debug(self, msg):
        if not msg.startswith("[debug]"):
            self.q.put(("log", msg))

    def info(self, msg):
        self.q.put(("log", msg))

    def warning(self, msg):
        self.q.put(("log", "Aviso: " + msg))

    def error(self, msg):
        self.q.put(("log", "Erro: " + msg))


# ---------------------------------------------------------------- widgets próprios
def card(parent, **kw):
    return ctk.CTkFrame(parent, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER, **kw)


_FONTS = {}


def font(size=13, bold=False, family=None):
    """Fonte compartilhada. Criar uma CTkFont nova em cada rótulo custa caro e deixa
    as listas longas (histórico) lentas para desenhar."""
    key = (size, bool(bold), family)
    f = _FONTS.get(key)
    if f is None:
        f = _FONTS[key] = ctk.CTkFont(size=size, weight="bold" if bold else "normal", **({"family": family} if family else {}))
    return f


def lbl(parent, text="", muted=False, size=13, bold=False, **kw):
    return ctk.CTkLabel(
        parent,
        text=text,
        text_color=MUTED if muted else TXT,
        font=font(size, bold),
        **kw,
    )


def btn(parent, text, command, kind="primary", width=None, **kw):
    styles = {
        "primary": dict(fg_color=ACCENT, hover_color=ACCENT_H, text_color="white"),
        "soft": dict(fg_color=SOFT, hover_color=SOFT_H, text_color=TXT),
        "danger": dict(fg_color=("#fde8e8", "#3a2227"), hover_color=("#fbd5d5", "#4a2a30"), text_color=RED),
        "ghost": dict(fg_color="transparent", hover_color=SOFT_H, text_color=MUTED),
    }[kw.pop("style", kind)]
    extra = {"width": width} if width else {}
    return ctk.CTkButton(parent, text=text, command=command, corner_radius=9, height=kw.pop("height", 36), **styles, **extra, **kw)


def menu(parent, variable, values, width=150, command=None):
    return ctk.CTkOptionMenu(
        parent,
        variable=variable,
        values=list(values),
        width=width,
        height=34,
        corner_radius=9,
        fg_color=FIELD,
        button_color=SOFT,
        button_hover_color=SOFT_H,
        text_color=TXT,
        dropdown_fg_color=CARD,
        dropdown_text_color=TXT,
        dropdown_hover_color=SOFT,
        command=command,
        dynamic_resizing=False,
    )


def entry(parent, variable=None, width=None, **kw):
    return ctk.CTkEntry(
        parent,
        textvariable=variable,
        height=36,
        corner_radius=9,
        fg_color=FIELD,
        border_color=BORDER,
        text_color=TXT,
        **({"width": width} if width else {}),
        **kw,
    )


def switch(parent, text, variable, command=None):
    return ctk.CTkSwitch(
        parent,
        text=text,
        variable=variable,
        onvalue=True,
        offvalue=False,
        progress_color=ACCENT,
        text_color=TXT,
        command=command,
    )


class PickList(ctk.CTkFrame):
    """Lista de seleção múltipla por clique (rápida mesmo com centenas de itens)."""

    def __init__(self, master, height=6, on_change=None):
        super().__init__(master, fg_color=FIELD, corner_radius=10, border_width=1, border_color=BORDER)
        font = ("Segoe UI", 10) if IS_WIN else None
        self.lb = tk.Listbox(
            self,
            height=height,
            selectmode="multiple",
            exportselection=False,
            activestyle="none",
            borderwidth=0,
            highlightthickness=0,
            relief="flat",
            **({"font": font} if font else {}),
        )
        self.sb = ctk.CTkScrollbar(self, command=self.lb.yview, width=12)
        self.lb.configure(yscrollcommand=self.sb.set)
        self.lb.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=8)
        self.sb.pack(side="right", fill="y", padx=3, pady=6)
        if on_change:
            self.lb.bind("<<ListboxSelect>>", lambda _e: on_change())
        self.restyle()

    def restyle(self):
        dark = ctk.get_appearance_mode() == "Dark"
        self.lb.configure(
            bg="#0f0f10" if dark else "#f4f4f5",
            fg="#f5f5f5" if dark else "#0f0f10",
            selectbackground="#ef4444" if dark else "#d62828",
            selectforeground="#ffffff",
        )

    def set(self, items):
        self.lb.delete(0, "end")
        for it in items:
            self.lb.insert("end", it)

    def clear(self):
        self.lb.delete(0, "end")

    def selected(self):
        return list(self.lb.curselection())

    def size(self):
        return self.lb.size()

    def select_all(self):
        self.lb.select_set(0, "end")
        self.lb.event_generate("<<ListboxSelect>>")

    def select_none(self):
        self.lb.select_clear(0, "end")
        self.lb.event_generate("<<ListboxSelect>>")

    def set_selected(self, indexes):
        self.lb.select_clear(0, "end")
        for i in indexes:
            self.lb.select_set(i)
        if indexes:
            self.lb.see(min(indexes))
        self.lb.event_generate("<<ListboxSelect>>")

    def get_all(self):
        return self.lb.get(0, "end")


class QueueRow(ctk.CTkFrame):
    """Um cartão da fila de downloads."""

    def __init__(self, master, title, desc, on_remove, on_up=None, on_down=None):
        super().__init__(master, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER)
        self.columnconfigure(0, weight=1)
        self.lbl_title = lbl(self, short(title), bold=True, size=14, anchor="w", justify="left")
        self.lbl_title.grid(row=0, column=0, sticky="ew", padx=(14, 6), pady=(10, 0))
        self.lbl_state = lbl(self, "Aguardando", muted=True, anchor="e")
        self.lbl_state.grid(row=0, column=1, sticky="e", padx=6, pady=(10, 0))
        acts = ctk.CTkFrame(self, fg_color="transparent")
        acts.grid(row=0, column=2, rowspan=2, padx=(0, 6))
        self.btn_up = ctk.CTkButton(
            acts, text="↑", width=24, height=24, corner_radius=8, fg_color="transparent",
            hover_color=SOFT_H, text_color=MUTED, command=on_up or (lambda: None),
        )
        self.btn_up.pack(side="left", padx=1)
        self.btn_down = ctk.CTkButton(
            acts, text="↓", width=24, height=24, corner_radius=8, fg_color="transparent",
            hover_color=SOFT_H, text_color=MUTED, command=on_down or (lambda: None),
        )
        self.btn_down.pack(side="left", padx=1)
        self.btn_x = ctk.CTkButton(
            acts, text="✕", width=28, height=28, corner_radius=8, fg_color="transparent",
            hover_color=SOFT_H, text_color=MUTED, command=on_remove,
        )
        self.btn_x.pack(side="left", padx=(2, 0))
        self.lbl_desc = lbl(self, short(desc, 80), muted=True, size=12, anchor="w")
        self.lbl_desc.grid(row=1, column=0, sticky="ew", padx=(14, 6))
        self.lbl_size = lbl(self, "", muted=True, size=12, anchor="e")
        self.lbl_size.grid(row=1, column=1, sticky="e", padx=6)
        self.bar = ctk.CTkProgressBar(self, height=6, corner_radius=3, progress_color=ACCENT, fg_color=FIELD)
        self.bar.set(0)
        self.bar.grid(row=2, column=0, columnspan=3, sticky="ew", padx=14, pady=(8, 12))

    def set_title(self, text):
        text = short(text)
        if text != getattr(self, "_title", None):
            self._title = text
            self.lbl_title.configure(text=text)

    def set_state(self, text, color=None):
        color = color or MUTED
        key = (text, color)
        if key != getattr(self, "_state", None):  # o mesmo texto a cada 80 ms custa caro à toa
            self._state = key
            self.lbl_state.configure(text=text, text_color=color)

    def set_progress(self, frac):
        frac = max(0.0, min(1.0, frac))
        empty = frac <= 0.001
        if empty != getattr(self, "_empty", None):  # evita a "pontinha" azul da barra vazia
            self._empty = empty
            self.bar.configure(progress_color=FIELD if empty else ACCENT)
        if abs(frac - getattr(self, "_frac", -1.0)) >= 0.001:
            self._frac = frac
            self.bar.set(frac)

    def set_size(self, text):
        if text != getattr(self, "_size_text", None):
            self._size_text = text
            self.lbl_size.configure(text=text)

    def set_desc(self, text, color=None):
        color = color or MUTED
        key = (text, color)
        if key != getattr(self, "_desc", None):
            self._desc = key
            self.lbl_desc.configure(text=text, text_color=color)

    def set_error(self, text):
        self.set_desc(short(text, 110), RED)


# ---------------------------------------------------------------- aplicação
class App(ctk.CTk):
    def __init__(self):
        self.cfg = load_settings()
        ctk.set_appearance_mode(THEMES.get(self.cfg["theme"], "system"))
        ctk.set_default_color_theme("blue")
        super().__init__(fg_color=BG)
        self.title(f"{APP_NAME}")
        w = min(1200, max(900, self.winfo_screenwidth() - 60))
        h = min(820, max(600, self.winfo_screenheight() - 100))
        self.geometry(f"{w}x{h}")
        self.minsize(900, 600)
        self._set_icon()

        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.worker = None
        self.workers = []            # um thread por download simultâneo (o worker é o primeiro, por compatibilidade)
        self.tray = None             # ícone na bandeja (Windows)
        self.tray_open_requested = False
        self.tray_quit_requested = False
        self.items = {}
        self.order = []
        self.seq = 0
        self.info = None
        self.analyzed_url = None
        self.audio_langs = []
        self.sub_items = []
        self.pl_index = []
        self.warned_ffmpeg = False
        self.thumb_img = None
        self.thumb_ph = None         # imagem transparente fixa: o rótulo da miniatura nunca fica sem imagem
        self.analyzing = False        # há uma análise em andamento (para destravar a tela se ela falhar)
        self.analyze_try = 0         # identifica a análise atual (respostas antigas são ignoradas)
        self.lists = []
        self.run_ids = set()
        self.run_ok = self.run_failed = 0   # resumo somado dos workers simultâneos
        self.run_active = 0
        self.run_parallel = 1               # quantos workers estão rodando (lido pelas threads)
        self.skip = set()            # itens que o usuário mandou parar pelo X do cartão
        self.stopped = 0             # quantos foram interrompidos assim nesta rodada
        self.running = False
        self.cur_speed = 0
        self.last_summary = None
        self.pages = {}
        self.page_ready = set()      # páginas já montadas (as outras só quando você abre)
        self.page_builders = {}
        self.stack = None
        self.nav = {}
        self.update_info = None
        self.upd_win = None
        self.toast_win = None
        self.power_win = None        # janela de contagem regressiva antes de desligar/suspender
        self.power_after = None
        self.power_kind = None
        self.power_left = 0
        self.history = load_history()
        self.hist_dirty = True       # a lista só é redesenhada quando a aba Histórico está aberta
        self.hist_rows = []          # itens do filtro atual
        self.hist_shown = 0          # quantos já foram desenhados
        self.log_backlog = []        # mensagens guardadas até a aba Registro ser aberta
        self.dirty_rows = set()      # fila: cartões que precisam de atualização
        self.dirty_total = False     # painel de progresso precisa de atualização
        self.stat_text = {}          # último texto de cada número do painel (evita redesenhar à toa)
        self.current_page = "download"

        self._make_vars()
        start_folder = folder_from_argv(sys.argv)  # menu de contexto do Windows: --folder "C:\..."
        if start_folder:
            self.v_folder.set(start_folder)
        self._build()
        self._show("download")
        self._on_mode()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Unmap>", self._on_unmap, add="+")
        if self.v_tray.get():
            self.after(400, self._start_tray)
        self.after(80, self._pump)
        self.after(500, self._startup_check)
        self.after(3000, self._startup_update_check)
        self.after(7000, self._startup_ytdlp_check)
        self.after(5000, cleanup_after_patch)

    # ------------------------------------------------------------ ícone
    def _set_icon(self):
        ico, png = resource_path("assets/VibeGrap_icon.ico"), resource_path("assets/VibeGrap_logo.png")
        try:
            if IS_WIN and os.path.isfile(ico):
                # o customtkinter redefine o ícone logo após abrir a janela; reaplicamos depois
                self.after(250, lambda: self.iconbitmap(ico))
            elif Image is not None and os.path.isfile(ico):
                from PIL import ImageTk
                im = Image.open(ico)
                im.size = max(im.info.get("sizes") or [im.size])
                self._icon_photo = ImageTk.PhotoImage(im.convert("RGBA"))
                self.iconphoto(True, self._icon_photo)
            elif os.path.isfile(png):
                self.iconphoto(True, tk.PhotoImage(file=png))
        except Exception:
            pass

    # ------------------------------------------------------------ variáveis
    def _make_vars(self):
        c = self.cfg
        self.v_folder = tk.StringVar(value=c["folder"])
        self.v_mode = tk.StringVar(value=c["mode"])
        self.v_plaudio = tk.BooleanVar(value=c["mode"] == "audio")  # atalho "só áudio" da aba Playlist
        self.v_plrange = tk.StringVar(value="")
        self.v_quality = tk.StringVar(value=BEST)
        self.v_container = tk.StringVar(value=c["container"])
        self.v_afmt = tk.StringVar(value=c["audio_fmt"])
        self.v_aq = tk.StringVar(value=c["audio_q"])
        self.v_lang = tk.StringVar()
        self.v_subtxt = tk.StringVar()
        self.v_sub_embed = tk.BooleanVar(value=False)
        self.v_sub_keep = tk.BooleanVar(value=True)
        self.v_playlist = tk.BooleanVar(value=False)
        self.v_start = tk.StringVar()
        self.v_end = tk.StringVar()
        self.v_precise = tk.BooleanVar(value=False)
        self.v_template = tk.StringVar(value=c["template"] if c["template"] in TEMPLATES else "Título")
        self.v_plfolder = tk.BooleanVar(value=c["playlist_folder"])
        self.v_limit = tk.StringVar(value=c["limit"])
        self.v_proxy = tk.StringVar(value=c["proxy"])
        self.v_browser = tk.StringVar(value=c["browser"] if c["browser"] in BROWSERS else "Nenhum")
        self.v_cookiefile = tk.StringVar(value=c["cookiefile"])
        self.v_meta = tk.BooleanVar(value=c["meta"])
        self.v_thumb = tk.BooleanVar(value=c["thumb"])
        self.v_overwrite = tk.BooleanVar(value=c["overwrite"])
        self.v_theme = tk.StringVar(value=c["theme"] if c["theme"] in THEMES else "Sistema")
        self.v_autoupdate = tk.BooleanVar(value=c["auto_update"])
        self.v_auto_ytdlp = tk.BooleanVar(value=c["auto_ytdlp"])
        self.v_notify = tk.BooleanVar(value=c["notify"])
        self.v_onfinish = tk.StringVar(value=c["on_finish"] if c["on_finish"] in ON_FINISH else ON_FINISH[0])
        self.v_parallel = tk.StringVar(
            value=PARALLEL_LABELS[c["parallel"] if c["parallel"] in PARALLEL_LABELS else 1]
        )
        self.v_sound = tk.BooleanVar(value=c["sound"])
        self.v_loudnorm = tk.BooleanVar(value=c["loudnorm"])
        self.v_tray = tk.BooleanVar(value=c["tray"] if IS_WIN else False)
        self.v_dateafter = tk.StringVar()
        self.v_datebefore = tk.StringVar()
        self.v_hsearch = tk.StringVar()
        self.v_status = tk.StringVar(value="Pronto.")
        self.v_audio_hint = tk.StringVar(value="Analise um link para listar as faixas de áudio disponíveis.")
        self.v_tools = tk.StringVar()
        self.v_tools_msg = tk.StringVar()

    # ------------------------------------------------------------ estrutura geral
    def _build(self):
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        self._build_sidebar()

        content = ctk.CTkFrame(self, fg_color="transparent")
        content.grid(row=0, column=1, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=1)
        stack = self.stack = ctk.CTkFrame(content, fg_color="transparent")
        stack.grid(row=0, column=0, sticky="nsew")
        stack.columnconfigure(0, weight=1)
        stack.rowconfigure(0, weight=1)
        self.page_builders = {
            "download": self._page_download,
            "queue": self._page_queue,
            "history": self._page_history,
            "settings": self._page_settings,
            "tools": self._page_tools,
            "log": self._page_log,
        }
        # Cada página só é montada na primeira visita. Montar as seis de uma vez deixava a
        # abertura lenta e qualquer redesenho (minimizar, trocar de aba) carregava widgets à toa.
        for name in self.page_builders:
            if name not in ("download", "queue"):
                self.pages[name] = ctk.CTkFrame(stack, fg_color="transparent")
        # estas duas existem desde o começo: a fila recebe itens e a tela inicial é o download
        self._build_page("download")
        self._build_page("queue")
        for page in self.pages.values():
            page.grid(row=0, column=0, sticky="nsew")
        self._build_total(content)
        self._set_total_active(False)

    def _build_page(self, name):
        """Monta a página na primeira vez que ela é aberta (as demais ficam só como lugar vazio)."""
        if name in self.page_ready:
            return self.pages[name]
        placeholder = self.pages.get(name)
        page = self.page_builders[name](self.stack)
        page.grid(row=0, column=0, sticky="nsew")
        if placeholder is not None:
            placeholder.destroy()
        self.pages[name] = page
        self.page_ready.add(name)
        if name == "log":
            self._flush_log()
        return page

    def _build_sidebar(self):
        side = ctk.CTkFrame(self, fg_color=SIDEBAR, corner_radius=0, width=230, border_width=0)
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)
        side.rowconfigure(10, weight=1)

        head = ctk.CTkFrame(side, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=18, pady=(22, 18))
        logo = resource_path("assets/VibeGrap_logo.png")
        logo_ok = False
        if Image is not None and os.path.isfile(logo):
            try:  # o logo é opcional: se algo falhar com imagens, o app abre mesmo assim
                img = trimmed_logo(logo)
                w = 148  # largura útil da barra lateral; a altura segue a proporção do logo (sem distorcer)
                self.logo_img = ctk.CTkImage(img, size=(w, max(1, round(w * img.height / img.width))))
                card = ctk.CTkFrame(head, fg_color="#000000", corner_radius=12)  # faixa preta: o logo é branco/vermelho
                card.pack(anchor="w")
                ctk.CTkLabel(card, image=self.logo_img, text="").pack(padx=8, pady=8)
                logo_ok = True
            except Exception:
                pass
        if not logo_ok:
            lbl(head, "VibeGrap", bold=True, size=17).pack(anchor="w")
            lbl(head, "Downloader", muted=True, size=12).pack(anchor="w")

        items = [
            ("download", "Novo download"),
            ("queue", "Fila"),
            ("history", "Histórico"),
            ("settings", "Configurações"),
            ("tools", "Ferramentas"),
            ("log", "Registro"),
        ]
        self.nav_ind = {}
        for i, (key, text) in enumerate(items, start=1):
            rowf = ctk.CTkFrame(side, fg_color="transparent")
            rowf.grid(row=i, column=0, sticky="ew", padx=12, pady=1)
            ind = ctk.CTkFrame(rowf, width=3, height=22, fg_color="transparent", corner_radius=2)
            ind.place(x=2, rely=0.5, anchor="w")
            b = ctk.CTkButton(
                rowf, text=text, anchor="w", height=38, corner_radius=10,
                fg_color="transparent", hover_color=SOFT_H, text_color=TXT,
                font=font(14), command=lambda k=key: self._show(k),
            )
            b.pack(fill="x", padx=(12, 0))
            self.nav[key] = b
            self.nav_ind[key] = ind

        self.btn_update = ctk.CTkButton(
            side, text="Verificar atualização", height=36, corner_radius=10, fg_color=SOFT,
            hover_color=SOFT_H, text_color=TXT, command=self._on_update_click,
        )
        self.btn_update.grid(row=11, column=0, sticky="ew", padx=16, pady=(0, 8))
        lbl(side, f"v{APP_VERSION}  ·  yt-dlp {YTDLP_VERSION}", muted=True, size=11).grid(
            row=12, column=0, sticky="w", padx=20, pady=(0, 16)
        )

    def _show(self, name):
        self._build_page(name)
        page = self.pages[name]
        for key, other in self.pages.items():
            if other is not page:  # só a página aberta fica mapeada: redesenhar as outras é caro
                other.grid_remove()
        page.grid(row=0, column=0, sticky="nsew")
        page.tkraise()
        self.current_page = name
        if name == "history" and self.hist_dirty:
            self._render_history()
        for key, b in self.nav.items():
            active = key == name
            b.configure(fg_color=SOFT if active else "transparent")
            ind = self.nav_ind.get(key)
            if ind is not None:
                ind.configure(fg_color=ACCENT if active else "transparent")
        self._update_total_visibility()

    def _header(self, parent, title, subtitle):
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.pack(fill="x", padx=4, pady=(0, 10))
        lbl(box, title, bold=True, size=24).pack(anchor="w")
        lbl(box, subtitle, muted=True, size=13).pack(anchor="w", pady=(2, 0))
        return box

    def _fit(self, host, wrap, padx=PAD_PAGE, maxw=MAX_CONTENT, pady=None):
        """Margem nas laterais e largura máxima centralizada (telas grandes não esticam tudo)."""
        def on_conf(e):
            extra = max(0, (e.width - maxw) // 2)
            opts = {"padx": (padx + extra, padx + extra)}
            if pady is not None:
                opts["pady"] = pady
            try:
                wrap.pack_configure(**opts)
            except tk.TclError:  # widget já destruído (fechando o programa)
                pass
        host.bind("<Configure>", on_conf, add="+")
        return wrap

    # ------------------------------------------------------------ painel de progresso total
    def _build_total(self, parent):
        tc = self.total_card = card(parent)
        tc.grid(row=1, column=0, sticky="ew", padx=PAD_PAGE, pady=(4, 22))
        tc.columnconfigure(0, weight=1)

        def on_conf(e):
            extra = max(0, (e.width - MAX_CONTENT) // 2)
            try:
                tc.grid_configure(padx=(PAD_PAGE + extra, PAD_PAGE + extra))
            except tk.TclError:
                pass
        parent.bind("<Configure>", on_conf, add="+")

        head = ctk.CTkFrame(tc, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 6))
        head.columnconfigure(1, weight=1)
        lbl(head, "Progresso total", bold=True, size=14).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(head, textvariable=self.v_status, text_color=MUTED, anchor="w", font=font(12)).grid(
            row=0, column=1, sticky="ew", padx=14
        )
        self.lbl_pct = lbl(head, "0%", bold=True, size=14)
        self.lbl_pct.grid(row=0, column=2, sticky="e")

        self.bar_total = ctk.CTkProgressBar(tc, height=12, corner_radius=6, progress_color=ACCENT, fg_color=FIELD)
        self.bar_total.set(0)
        self.bar_total.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 10))

        stats = ctk.CTkFrame(tc, fg_color="transparent")
        stats.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 14))
        self.total_stats = stats
        self.total_active = None
        self.stat = {}
        for i, (key, caption) in enumerate(
            (("items", "Itens"), ("bytes", "Baixado / Total"), ("speed", "Velocidade"), ("eta", "Tempo restante"))
        ):
            stats.columnconfigure(i, weight=1, uniform="stat")
            lbl(stats, caption, muted=True, size=11).grid(row=0, column=i, sticky="w")
            value = lbl(stats, "—", bold=True, size=14)
            value.grid(row=1, column=i, sticky="w")
            self.stat[key] = value

    def _update_total_visibility(self):
        """O painel de progresso só interessa nas telas de download e fila."""
        if not getattr(self, "total_card", None):
            return
        if self.current_page in ("download", "queue"):
            self.total_card.grid()
        else:
            self.total_card.grid_remove()

    def _set_total_active(self, active):
        """Sem download em andamento o painel fica só com a linha de status (sem barra/números)."""
        if not getattr(self, "total_card", None) or active == getattr(self, "total_active", None):
            return
        self.total_active = active
        if active:
            self.bar_total.grid()
            self.total_stats.grid()
            self.lbl_pct.grid()
        else:
            self.bar_total.grid_remove()
            self.total_stats.grid_remove()
            self.lbl_pct.grid_remove()

    # ------------------------------------------------------------ página: novo download
    def _page_download(self, parent):
        # a página é um quadro comum (para o tkraise funcionar); a rolagem fica dentro dele
        page = ctk.CTkFrame(parent, fg_color="transparent")

        # --- destino e ações: barra fixa no rodapé (sempre visível, sem precisar rolar)
        c = card(page)
        c.pack(side="bottom", fill="x", padx=PAD_PAGE, pady=(6, 10))
        self._fit(page, c, pady=(6, 10))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=12)
        row.columnconfigure(1, weight=1)
        lbl(row, "Salvar em", muted=True).grid(row=0, column=0, sticky="w", padx=(0, 10))
        entry(row, self.v_folder).grid(row=0, column=1, sticky="ew")
        btn(row, "Escolher…", self._choose_folder, "soft", width=92).grid(row=0, column=2, padx=(8, 0))
        btn(row, "Abrir", lambda: open_folder(self.v_folder.get()), "ghost", width=52).grid(row=0, column=3, padx=(2, 0))
        btn(row, "Baixar agora", self._download_now, "primary", width=130).grid(row=0, column=4, padx=(18, 0))

        scroll = ctk.CTkScrollableFrame(page, fg_color="transparent", corner_radius=0)
        scroll.pack(fill="both", expand=True)
        wrap = ctk.CTkFrame(scroll, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=PAD_PAGE, pady=(18, 0))
        self._fit(scroll, wrap, pady=(18, 0))
        self._header(wrap, "Novo download", "Cole um link, analise e escolha formato, faixa de áudio e legendas.")

        # --- link
        c = card(wrap)
        c.pack(fill="x", pady=6)
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(16, 8))
        row.columnconfigure(0, weight=1)
        self.ent_url = ctk.CTkEntry(
            row, height=42, corner_radius=10, fg_color=FIELD, border_color=BORDER, text_color=TXT,
            placeholder_text="Cole aqui o link do vídeo ou da playlist",
        )
        self.ent_url.grid(row=0, column=0, sticky="ew")
        self.ent_url.bind("<Return>", lambda _e: self._analyze())
        btn(row, "Colar", self._paste, "soft", width=80, height=42).grid(row=0, column=1, padx=(8, 0))
        self.btn_analyze = btn(row, "Analisar", self._analyze, "primary", width=110, height=42)
        self.btn_analyze.grid(row=0, column=2, padx=(8, 0))
        row2 = ctk.CTkFrame(c, fg_color="transparent")
        row2.pack(fill="x", padx=16, pady=(0, 4))
        switch(row2, "É um link de playlist (ou vídeo dentro de uma)", self.v_playlist).pack(side="left")
        row3 = ctk.CTkFrame(c, fg_color="transparent")
        row3.pack(fill="x", padx=16, pady=(0, 14))
        btn(row3, "Buscar no YouTube…", self._search_dialog, "ghost", width=150, height=30).pack(side="left")
        btn(row3, "Adicionar à fila", self._add_clicked, "soft", width=140, height=30).pack(side="right")
        btn(row3, "Vários links…", self._batch_dialog, "ghost", width=96, height=30).pack(side="right", padx=(0, 6))

        # --- informações do vídeo
        c = card(wrap)
        c.pack(fill="x", pady=6)
        inner = ctk.CTkFrame(c, fg_color="transparent")
        inner.pack(fill="x", padx=16, pady=14)
        self.lbl_thumb = ctk.CTkLabel(
            inner, text="Sem\nminiatura", width=176, height=99, corner_radius=10,
            fg_color=FIELD, text_color=MUTED, font=font(12),
        )
        self.lbl_thumb.pack(side="left")
        txt = ctk.CTkFrame(inner, fg_color="transparent")
        txt.pack(side="left", fill="both", expand=True, padx=(16, 0))
        self.lbl_title = lbl(txt, "Nenhum link analisado ainda", bold=True, size=16, anchor="w", justify="left", wraplength=640)
        self.lbl_title.pack(anchor="w", fill="x")
        self.lbl_meta = lbl(txt, "O título, a duração e o tamanho estimado aparecem aqui.", muted=True, anchor="w", justify="left", wraplength=640)
        self.lbl_meta.pack(anchor="w", fill="x", pady=(4, 0))
        self.lbl_stats = lbl(txt, "", muted=True, size=12, anchor="w", justify="left", wraplength=640)
        self.lbl_stats.pack(anchor="w", fill="x", pady=(4, 0))

        def fit_text(e):  # largura disponível muda com a janela: quebre o texto em vez de cortar
            largura = max(180, e.width - 4)
            for l in (self.lbl_title, self.lbl_meta, self.lbl_stats):
                l.configure(wraplength=largura)
        txt.bind("<Configure>", fit_text, add="+")

        # --- opções
        c = card(wrap)
        c.pack(fill="x", pady=6)
        self.tabs = ctk.CTkTabview(
            c, height=TAB_H_SEM_AUDIO, corner_radius=12, fg_color="transparent",
            segmented_button_selected_color=SEL, segmented_button_selected_hover_color=SEL_H,
            segmented_button_unselected_color=SOFT, segmented_button_unselected_hover_color=SOFT_H,
            text_color=TXT,
        )
        self.tabs.pack(fill="x", padx=12, pady=(8, 10))
        self._tab_format(self.tabs.add("Formato e áudio"))
        self._tab_subs(self.tabs.add("Legendas"))
        self._tab_playlist(self.tabs.add("Playlist e trecho"))
        ctk.CTkFrame(wrap, fg_color="transparent", height=12).pack()
        return page

    def _tab_format(self, tab):
        top = ctk.CTkFrame(tab, fg_color="transparent")
        top.pack(fill="x", pady=(4, 8))
        self.seg_mode = ctk.CTkSegmentedButton(
            top, values=list(MODE_LABELS), command=self._on_seg, height=34,
            selected_color=SEL, selected_hover_color=SEL_H,
            unselected_color=SOFT, unselected_hover_color=SOFT_H, text_color=TXT,
        )
        self.seg_mode.pack(side="left")
        self.seg_mode.set("Só áudio" if self.v_mode.get() == "audio" else "Vídeo + áudio")

        grid = ctk.CTkFrame(tab, fg_color="transparent")
        grid.pack(fill="x", pady=(0, 8))
        specs = (
            ("Qualidade máxima", "om_quality", self.v_quality, GENERIC_QUALITIES, 170, self._update_estimate),
            ("Contêiner", "om_container", self.v_container, CONTAINERS, 110, None),
            ("Formato do áudio", "om_afmt", self.v_afmt, AUDIO_FORMATS, 130, None),
            ("Qualidade (kbps)", "om_aq", self.v_aq, AUDIO_BITRATES, 110, None),
        )
        for i, (caption, attr, var, values, width, cmd) in enumerate(specs):
            col = ctk.CTkFrame(grid, fg_color="transparent")
            col.grid(row=0, column=i, padx=(0, 14), sticky="w")
            lbl(col, caption, muted=True, size=12).pack(anchor="w")
            om = menu(col, var, values, width=width, command=(lambda _v, c=cmd: c() if c else None))
            om.pack(anchor="w", pady=(2, 0))
            setattr(self, attr, om)

        mp4_note = lbl(tab, "MP4 fica em H.264/AAC (compatível com WhatsApp, TVs e celulares); MKV/WEBM mantêm o codec original.",
                       muted=True, size=12)
        mp4_note.pack(anchor="w", pady=(0, 4))
        tab.bind("<Configure>", lambda e, l=mp4_note: l.configure(wraplength=max(200, e.width - 8)), add="+")

        # faixas de áudio: só aparecem quando há mais de uma para escolher (antes disso a tela fica limpa)
        self.audio_box = ctk.CTkFrame(tab, fg_color="transparent")
        self.audio_box.pack(fill="x")
        lbl(self.audio_box, "Faixas de áudio (idiomas / dublagens)", bold=True).pack(anchor="w", pady=(6, 2))
        row = ctk.CTkFrame(self.audio_box, fg_color="transparent")
        row.pack(fill="x")
        row.columnconfigure(0, weight=1)
        self.pl_audio = PickList(row, height=4, on_change=self._update_estimate)
        self.lists.append(self.pl_audio)
        self.pl_audio.grid(row=0, column=0, sticky="ew")
        self.audio_note = lbl(row, "Faixa de áudio: a padrão de cada vídeo — use o idioma preferido ao lado.",
                              muted=True, size=12, anchor="w", justify="left", wraplength=420)
        self.audio_note.grid(row=0, column=0, sticky="w")
        self.audio_note.grid_remove()
        side = ctk.CTkFrame(row, fg_color="transparent")
        side.grid(row=0, column=1, sticky="n", padx=(14, 0))
        ctk.CTkLabel(side, textvariable=self.v_audio_hint, text_color=MUTED, wraplength=320, justify="left", anchor="w",
                     font=font(12)).pack(anchor="w")
        lbl(side, "Ou digite o idioma preferido (ex.: pt, en, ja)", size=12, muted=True).pack(anchor="w", pady=(8, 2))
        entry(side, self.v_lang, width=140).pack(anchor="w")
        self._show_audio_box(False)

    def _tab_subs(self, tab):
        row = ctk.CTkFrame(tab, fg_color="transparent")
        row.pack(fill="both", expand=True, pady=6)
        row.columnconfigure(0, weight=1)
        self.pl_subs = PickList(row, height=8)
        self.lists.append(self.pl_subs)
        self.pl_subs.grid(row=0, column=0, sticky="nsew")
        side = ctk.CTkFrame(row, fg_color="transparent")
        side.grid(row=0, column=1, sticky="n", padx=(14, 0))
        lbl(side, "Clique nos idiomas desejados na lista\nou digite os códigos (ex.: pt,en):", muted=True, size=12, justify="left", anchor="w").pack(anchor="w")
        entry(side, self.v_subtxt, width=240).pack(anchor="w", pady=(6, 10))
        switch(side, "Embutir legendas no vídeo", self.v_sub_embed).pack(anchor="w", pady=3)
        switch(side, "Manter também o arquivo .srt", self.v_sub_keep).pack(anchor="w", pady=3)

    def _tab_playlist(self, tab):
        rng = ctk.CTkFrame(tab, fg_color="transparent")
        rng.pack(fill="x", pady=(6, 0))
        lbl(rng, "Itens", muted=True).pack(side="left")
        self.ent_plrange = entry(rng, self.v_plrange, width=230, placeholder_text="ex.: 1-10, 15, 20-25")
        self.ent_plrange.pack(side="left", padx=(8, 8))
        self.ent_plrange.bind("<Return>", lambda _e: self._pl_apply())
        btn(rng, "Aplicar", self._pl_apply, "soft", width=90).pack(side="left")
        self.lbl_plcount = lbl(rng, "", muted=True, size=12)
        self.lbl_plcount.pack(side="left", padx=12)

        row = ctk.CTkFrame(tab, fg_color="transparent")
        row.pack(fill="x", pady=(6, 8))
        row.columnconfigure(0, weight=1)
        self.pl_items = PickList(row, height=4, on_change=self._pl_count)
        self.lists.append(self.pl_items)
        self.pl_items.grid(row=0, column=0, sticky="ew")
        side = ctk.CTkFrame(row, fg_color="transparent")
        side.grid(row=0, column=1, sticky="n", padx=(14, 0))
        btn(side, "Selecionar tudo", self.pl_items.select_all, "soft", width=150).pack(pady=(0, 6))
        btn(side, "Limpar seleção", self.pl_items.select_none, "soft", width=150).pack()

        dates = ctk.CTkFrame(tab, fg_color="transparent")
        dates.pack(fill="x", pady=(0, 8))
        lbl(dates, "Só publicados", muted=True).pack(side="left")
        entry(dates, self.v_dateafter, width=110, placeholder_text="AAAA-MM-DD").pack(side="left", padx=(6, 10))
        lbl(dates, "até", muted=True).pack(side="left")
        entry(dates, self.v_datebefore, width=110, placeholder_text="AAAA-MM-DD").pack(side="left", padx=(6, 10))
        lbl(dates, "vale para canais e playlists", muted=True, size=12).pack(side="left")

        sw = ctk.CTkFrame(tab, fg_color="transparent")
        sw.pack(fill="x", pady=(0, 10))
        switch(sw, "Extrair só o áudio de todos os itens", self.v_plaudio, self._on_pl_audio).pack(side="left")
        lbl(sw, "usa o formato e a qualidade da aba “Formato e áudio”", muted=True, size=12).pack(side="left", padx=12)

        lbl(tab, "Baixar só um trecho (vídeo único)", bold=True).pack(anchor="w", pady=(4, 2))
        cut = ctk.CTkFrame(tab, fg_color="transparent")
        cut.pack(fill="x")
        lbl(cut, "Início", muted=True).pack(side="left")
        entry(cut, self.v_start, width=100).pack(side="left", padx=(6, 14))
        lbl(cut, "Fim", muted=True).pack(side="left")
        entry(cut, self.v_end, width=100).pack(side="left", padx=(6, 14))
        lbl(cut, "ex.: 1:30  ou  01:02:03", muted=True, size=12).pack(side="left")
        switch(cut, "Corte preciso (mais lento)", self.v_precise).pack(side="left", padx=18)

    # ------------------------------------------------------------ página: fila
    def _page_queue(self, parent):
        page = ctk.CTkFrame(parent, fg_color="transparent")
        wrap = ctk.CTkFrame(page, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=PAD_PAGE, pady=(18, 0))
        self._fit(page, wrap, pady=(18, 0))
        self._header(wrap, "Fila de downloads", "Acompanhe cada item. Os que falharem podem ser tentados de novo.")
        bar = ctk.CTkFrame(wrap, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 8))
        self.btn_start = btn(bar, "Iniciar fila", self._start_queue, "primary", width=130)
        self.btn_start.pack(side="left")
        self.btn_cancel = btn(bar, "Cancelar", self._cancel, "danger", width=110)
        self.btn_cancel.pack(side="left", padx=8)
        self.btn_cancel.configure(state="disabled")
        btn(bar, "Limpar concluídos", self._clear_done, "soft", width=150).pack(side="left")

        # fila vazia vira um convite (com botão), não um aviso solto no meio da tela
        self.empty_q = card(wrap)
        empty_in = ctk.CTkFrame(self.empty_q, fg_color="transparent")
        empty_in.pack(fill="x", padx=22, pady=20)
        lbl(empty_in, "A fila está vazia", bold=True, size=16).pack(anchor="w")
        self.lbl_empty = lbl(empty_in, "Adicione um link em “Novo download”.", muted=True)
        self.lbl_empty.pack(anchor="w", pady=(4, 12))
        btn(empty_in, "Novo download", lambda: self._show("download"), "primary", width=150).pack(anchor="w")
        self.empty_q.pack(fill="x", pady=(6, 0))

        self.qframe = ctk.CTkScrollableFrame(wrap, fg_color="transparent", corner_radius=0)
        self._update_queue_nav()  # fila vazia: só o convite aparece (a lista entra quando houver item)
        return page

    # ------------------------------------------------------------ página: histórico
    def _page_history(self, parent):
        page = ctk.CTkFrame(parent, fg_color="transparent")
        wrap = ctk.CTkFrame(page, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=PAD_PAGE, pady=(18, 0))
        self._fit(page, wrap, pady=(18, 0))
        self._header(wrap, "Histórico", "O que você já baixou. Fica salvo mesmo depois de fechar o programa.")
        bar = ctk.CTkFrame(wrap, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 8))
        self.ent_hsearch = entry(bar, self.v_hsearch, placeholder_text="Buscar por título ou link…")
        self.ent_hsearch.pack(side="left", fill="x", expand=True)
        btn(bar, "Limpar histórico", self._clear_history, "soft", width=150).pack(side="left", padx=(8, 0))
        self.v_hsearch.trace_add("write", lambda *_: self._render_history())
        self.empty_h = ctk.CTkFrame(wrap, fg_color="transparent")
        self.empty_h.pack(pady=(10, 0))
        self.lbl_hempty = lbl(self.empty_h, "", muted=True)
        self.lbl_hempty.pack()
        self.btn_hempty = btn(self.empty_h, "Novo download", lambda: self._show("download"), "soft", width=150)
        self.hframe = ctk.CTkScrollableFrame(wrap, fg_color="transparent", corner_radius=0)
        self.hframe.pack(fill="both", expand=True)
        self.btn_hmore = btn(wrap, "Mostrar mais", self._history_more, "soft", width=180)
        self.lbl_hmore = lbl(wrap, "", muted=True, size=12)
        self._render_history()
        return page

    def _render_history(self):
        """Recomeça a lista do histórico (busca, item novo, limpeza) e desenha o primeiro lote."""
        if getattr(self, "hframe", None) is None:  # a aba Histórico ainda não foi montada
            self.hist_dirty = True
            return
        self.hist_dirty = False
        for w in self.hframe.winfo_children():
            w.destroy()
        self.hist_rows = filter_history(self.history, self.v_hsearch.get())
        self.hist_shown = 0
        self.nav["history"].configure(text="Histórico")
        if not self.hist_rows:
            self.lbl_hempty.configure(
                text="Nada encontrado." if self.history else "Ainda não há downloads no histórico."
            )
            # o convite só vale quando o histórico está vazio de verdade (busca sem resultado não é convite)
            if self.history:
                self.btn_hempty.pack_forget()
            elif not self.btn_hempty.winfo_manager():
                self.btn_hempty.pack(pady=(6, 0))
            if not self.empty_h.winfo_manager():
                # a lista é um CTkScrollableFrame: reempacotar é o jeito de deixá-la depois do convite
                self.empty_h.pack(pady=(10, 0))
                self.hframe.pack_forget()
                self.hframe.pack(fill="both", expand=True)
            self.btn_hmore.pack_forget()
            self.lbl_hmore.pack_forget()
            return
        self.lbl_hempty.configure(text="")
        self.btn_hempty.pack_forget()
        self.empty_h.pack_forget()
        self._history_more()

    def _history_more(self):
        """Desenha o próximo lote. Montar 100 cartões de uma vez travava a janela por segundos."""
        rows = self.hist_rows
        end = min(len(rows), self.hist_shown + HISTORY_BATCH, HISTORY_SHOWN_MAX)
        for e in rows[self.hist_shown:end]:
            self._history_row(e)
        self.hist_shown = end
        rest = min(len(rows), HISTORY_SHOWN_MAX) - end
        if rest > 0:
            self.btn_hmore.configure(text=f"Mostrar mais ({rest})")
            if not self.btn_hmore.winfo_manager():
                self.btn_hmore.pack(pady=(4, 0))
        else:
            self.btn_hmore.pack_forget()
        if len(rows) > HISTORY_SHOWN_MAX:
            self.lbl_hmore.configure(text=f"Mostrando os {HISTORY_SHOWN_MAX} mais recentes. Use a busca para achar os outros.")
            if not self.lbl_hmore.winfo_manager():
                self.lbl_hmore.pack(pady=(4, 8))
        else:
            self.lbl_hmore.pack_forget()

    def _history_row(self, e):
        r = ctk.CTkFrame(self.hframe, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER)
        r.pack(fill="x", pady=5, padx=2)
        r.columnconfigure(0, weight=1)
        lbl(r, short(e.get("title") or e["url"]), bold=True, size=14, anchor="w", justify="left").grid(
            row=0, column=0, sticky="ew", padx=14, pady=(10, 0))
        ok = e.get("status") != "Erro"
        info = " · ".join(x for x in (e.get("date", ""), fmt_size(e["size"]) if e.get("size") else "", e.get("status", "")) if x)
        l2 = lbl(r, info, muted=True, size=12, anchor="w")
        if not ok:
            l2.configure(text_color=RED)
        l2.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))
        acts = ctk.CTkFrame(r, fg_color="transparent")
        acts.grid(row=0, column=1, rowspan=2, padx=10)
        btn(acts, "Abrir pasta", lambda f=e.get("folder", ""): open_folder(f), "soft", width=100).pack(side="left", padx=3)
        btn(acts, "Copiar link", lambda u=e["url"]: self._copy_text(u), "soft", width=100).pack(side="left", padx=3)
        btn(acts, "Usar de novo", lambda u=e["url"]: self._reuse_url(u), "soft", width=110).pack(side="left", padx=3)

    def _copy_text(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.v_status.set("Link copiado.")

    def _reuse_url(self, url):
        self.ent_url.delete(0, "end")
        self.ent_url.insert(0, url)
        self._show("download")

    def _clear_history(self):
        if self.history and messagebox.askyesno("Limpar histórico", "Apagar todo o histórico? Os arquivos baixados não são apagados."):
            self.history = []
            save_history([])
            self._render_history()

    def _record_history(self, it, status):
        size = it.get("done") or 0
        entry = {
            "title": re.sub(r"^\[Playlist\]\s*", "", it.get("title") or ""),
            "url": it["url"],
            "folder": (it.get("opts", {}).get("paths") or {}).get("home", ""),
            "size": int(size),
            "status": status,
            "date": time.strftime("%d/%m/%Y %H:%M"),
        }
        self.history.insert(0, entry)
        del self.history[HISTORY_MAX:]
        save_history(self.history)
        self.hist_dirty = True
        if self.current_page == "history" and self.state() != "iconic":
            self._render_history()

    # ------------------------------------------------------------ aviso ao terminar
    def _should_notify(self):
        try:
            return self.state() == "iconic" or self.focus_displayof() is None
        except Exception:  # noqa: BLE001
            return False

    def _toast(self, title, text, ms=8000):
        """Pequeno aviso no canto da tela (funciona em qualquer sistema, sem depender de nada extra)."""
        try:
            if self.toast_win is not None and self.toast_win.winfo_exists():
                self.toast_win.destroy()
            t = self.toast_win = ctk.CTkToplevel(self, fg_color=BG)
            t.overrideredirect(True)
            t.attributes("-topmost", True)
            box = ctk.CTkFrame(t, fg_color=CARD, border_width=2, border_color=ACCENT, corner_radius=12)
            box.pack(fill="both", expand=True)
            lbl(box, title, bold=True, size=14).pack(anchor="w", padx=16, pady=(12, 0))
            ctk.CTkLabel(box, text=text, text_color=MUTED, justify="left", anchor="w", wraplength=300,
                         font=font(12)).pack(anchor="w", padx=16, pady=(2, 12))
            t.update_idletasks()
            w, h = max(t.winfo_reqwidth(), 340), t.winfo_reqheight()
            t.geometry(f"{w}x{h}+{self.winfo_screenwidth() - w - 24}+{self.winfo_screenheight() - h - 72}")

            def open_app(_e=None):
                t.destroy()
                self.deiconify()
                self.lift()
                self.focus_force()

            for widget in (t, box, *box.winfo_children()):
                widget.bind("<Button-1>", open_app)
            t.after(ms, lambda: t.winfo_exists() and t.destroy())
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ desligar/suspender ao terminar
    def _arm_power_off(self, kind):
        """Contagem regressiva antes de desligar/suspender: sem cancelar, a ação acontece no fim."""
        if self.power_win is not None and self.power_win.winfo_exists():
            return
        self.power_kind = kind
        self.power_left = POWER_DELAY
        verbo = "desligado" if kind == "shutdown" else "suspenso"
        win = self.power_win = ctk.CTkToplevel(self, fg_color=BG)
        win.title("Desligar ao terminar")
        win.resizable(False, False)
        win.attributes("-topmost", True)
        box = card(win)
        box.pack(fill="both", expand=True, padx=16, pady=16)
        lbl(box, "Downloads concluídos", bold=True, size=16).pack(anchor="w", padx=18, pady=(16, 2))
        self.power_num = lbl(box, str(POWER_DELAY), bold=True, size=36)
        self.power_num.pack(anchor="w", padx=18)
        lbl(box, f"O computador será {verbo} quando a contagem chegar a zero.\n"
                 "Clique em Cancelar para continuar ligado.",
            muted=True, size=12, justify="left", anchor="w", wraplength=340).pack(anchor="w", padx=18, pady=(2, 0))
        rowb = ctk.CTkFrame(box, fg_color="transparent")
        rowb.pack(fill="x", padx=18, pady=(12, 16))
        btn(rowb, "Cancelar", self._cancel_power_off, "soft", width=120).pack(side="left")
        btn(rowb, "Desligar agora" if kind == "shutdown" else "Suspender agora",
            self._do_power_off, "primary", width=150).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", self._cancel_power_off)
        win.update_idletasks()
        w, h = max(win.winfo_reqwidth(), 380), win.winfo_reqheight()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        if self.state() == "normal":  # janela minimizada fica em -32000: nesse caso, centralize na tela
            x = self.winfo_rootx() + (self.winfo_width() - w) // 2
            y = self.winfo_rooty() + (self.winfo_height() - h) // 3
        else:
            x, y = (sw - w) // 2, (sh - h) // 3
        x = min(max(0, x), max(0, sw - w))
        y = min(max(0, y), max(0, sh - h))
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.deiconify()
        win.lift()
        try:
            win.focus_force()
        except Exception:  # noqa: BLE001
            pass
        self.power_after = self.after(1000, self._power_tick)

    def _power_tick(self):
        self.power_after = None
        if self.power_win is None or not self.power_win.winfo_exists():
            return
        self.power_left -= 1
        self.power_num.configure(text=str(max(0, self.power_left)))
        if self.power_left <= 0:
            self._do_power_off()
        else:
            self.power_after = self.after(1000, self._power_tick)

    def _close_power_win(self):
        if self.power_after is not None:
            try:
                self.after_cancel(self.power_after)
            except Exception:  # noqa: BLE001
                pass
            self.power_after = None
        if self.power_win is not None:
            try:
                if self.power_win.winfo_exists():
                    self.power_win.destroy()
            except Exception:  # noqa: BLE001
                pass
            self.power_win = None

    def _cancel_power_off(self, quiet=False):
        kind = self.power_kind
        self._close_power_win()
        if not quiet and kind:
            verbo = "desligado" if kind == "shutdown" else "suspenso"
            self.v_status.set(f"Cancelado: o computador não será {verbo}.")

    def _do_power_off(self):
        kind = self.power_kind or "shutdown"
        self._close_power_win()
        err = power_off(kind)
        if err:
            self.v_status.set("Não foi possível concluir a ação.")
            messagebox.showerror("Desligar ao terminar", "Não foi possível concluir a ação.\n\n" + err)
        else:
            self.v_status.set("Desligando o computador…" if kind == "shutdown" else "Suspendendo o computador…")

    # ------------------------------------------------------------ atualização automática do yt-dlp
    def _startup_ytdlp_check(self):
        if self.v_auto_ytdlp.get() and FROZEN:
            threading.Thread(target=self._ytdlp_auto_worker, daemon=True).start()

    def _ytdlp_auto_worker(self):
        try:
            latest = ytdlp_latest_version()
            if not is_newer(latest, YTDLP_VERSION):
                self.q.put(("ytdlp", "uptodate", latest))
                return
            if os.path.isfile(UPDATE_ZIPAPP + ".new"):
                return  # já há uma atualização esperando a próxima abertura
            stage_ytdlp_update()
            self.q.put(("ytdlp", "staged", latest))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("ytdlp", "error", str(exc)))

    def _on_ytdlp_msg(self, msg):
        kind, val = msg[1], msg[2]
        if kind == "staged":
            self._log(f"yt-dlp {val} baixado e verificado. Entra em uso na próxima vez que abrir o programa.")
            self.v_status.set(f"yt-dlp {val} pronto: será usado na próxima abertura.")
        elif kind == "uptodate":
            self._log(f"yt-dlp está em dia ({YTDLP_VERSION}).")
        else:
            self._log(f"Não consegui verificar/atualizar o yt-dlp agora: {val}")

    # ------------------------------------------------------------ página: configurações
    def _page_settings(self, parent):
        page = ctk.CTkFrame(parent, fg_color="transparent")
        scroll = ctk.CTkScrollableFrame(page, fg_color="transparent", corner_radius=0)
        scroll.pack(fill="both", expand=True)
        wrap = ctk.CTkFrame(scroll, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=PAD_PAGE, pady=(18, 0))
        self._fit(scroll, wrap, pady=(18, 0))
        self._header(wrap, "Configurações", "Preferências gerais. Tudo é salvo automaticamente.")

        c = card(wrap)
        c.pack(fill="x", pady=6)
        g = ctk.CTkFrame(c, fg_color="transparent")
        g.pack(fill="x", padx=18, pady=16)
        g.columnconfigure(1, weight=1)

        def row(r, caption, widget_factory, hint=""):
            lbl(g, caption).grid(row=r, column=0, sticky="w", pady=7, padx=(0, 16))
            w = widget_factory(g)
            w.grid(row=r, column=1, sticky="ew", pady=7)
            if hint:
                lbl(g, hint, muted=True, size=12).grid(row=r, column=2, sticky="w", padx=(12, 0))

        row(0, "Aparência", lambda p: menu(p, self.v_theme, list(THEMES), width=160, command=self._set_theme))
        row(1, "Nome do arquivo", lambda p: menu(p, self.v_template, list(TEMPLATES), width=240))
        row(2, "Limite de velocidade", lambda p: entry(p, self.v_limit, width=160), "ex.: 500K, 2M")
        row(3, "Proxy", lambda p: entry(p, self.v_proxy), "ex.: http://127.0.0.1:8080")
        row(4, "Cookies do navegador",
            lambda p: menu(p, self.v_browser, BROWSERS, width=160, command=self._on_browser_pick),
            "para login ou restrição de idade")

        def cookie_row(p):
            f = ctk.CTkFrame(p, fg_color="transparent")
            f.columnconfigure(0, weight=1)
            entry(f, self.v_cookiefile).grid(row=0, column=0, sticky="ew")
            btn(f, "Escolher…", self._choose_cookies, "soft", width=96).grid(row=0, column=1, padx=(8, 0))
            return f

        row(5, "ou arquivo cookies.txt", cookie_row, "funciona com qualquer navegador")
        row(6, "Downloads simultâneos",
            lambda p: menu(p, self.v_parallel, list(PARALLEL_LABELS.values()), width=180,
                           command=self._on_parallel_change),
            "vale na hora, mesmo com a fila rodando")
        self.lbl_ckhint = lbl(wrap, "", muted=True, size=12, anchor="w", justify="left", wraplength=760)
        self.lbl_ckhint.pack(anchor="w", padx=18, pady=(0, 4))
        self._refresh_cookie_hint()

        ckacts = ctk.CTkFrame(wrap, fg_color="transparent")
        ckacts.pack(fill="x", padx=18, pady=(0, 6))
        btn(ckacts, "Testar acesso ao site…", self._test_cookies_dialog, "primary").pack(side="left")
        btn(ckacts, "Como exportar cookies.txt…", self._cookies_help_dialog, "soft").pack(side="left", padx=(8, 0))

        c = card(wrap)
        c.pack(fill="x", pady=6)
        s = ctk.CTkFrame(c, fg_color="transparent")
        s.pack(fill="x", padx=18, pady=16)
        switch(s, "Pasta própria para playlists", self.v_plfolder).pack(anchor="w", pady=5)
        switch(s, "Gravar metadados e capítulos no arquivo", self.v_meta).pack(anchor="w", pady=5)
        switch(s, "Embutir miniatura (capa) no arquivo", self.v_thumb).pack(anchor="w", pady=5)
        switch(s, "Sobrescrever arquivos já existentes", self.v_overwrite).pack(anchor="w", pady=5)
        switch(s, "Verificar se há versão nova do programa ao abrir", self.v_autoupdate).pack(anchor="w", pady=5)
        switch(s, "Manter o yt-dlp atualizado sozinho (confere o hash oficial)", self.v_auto_ytdlp).pack(anchor="w", pady=5)
        switch(s, "Avisar quando os downloads terminarem (com o programa em segundo plano)", self.v_notify).pack(anchor="w", pady=5)
        switch(s, "Tocar um som quando os downloads terminarem", self.v_sound).pack(anchor="w", pady=5)
        switch(s, "Normalizar o volume dos áudios (loudnorm)", self.v_loudnorm).pack(anchor="w", pady=5)
        switch(s, "Minimizar para a bandeja (Windows)", self.v_tray, command=self._toggle_tray).pack(anchor="w", pady=5)

        # --- backup das preferências
        c = card(wrap)
        c.pack(fill="x", pady=6)
        s = ctk.CTkFrame(c, fg_color="transparent")
        s.pack(fill="x", padx=18, pady=16)
        lbl(s, "Backup das preferências", bold=True).pack(anchor="w")
        lbl(s, "Leva pasta, tema, cookies, limites e as demais opções para outro computador.",
            muted=True, size=12).pack(anchor="w", pady=(2, 8))
        rowb = ctk.CTkFrame(s, fg_color="transparent")
        rowb.pack(anchor="w")
        btn(rowb, "Exportar…", self._export_cfg, "soft", width=130).pack(side="left")
        btn(rowb, "Importar…", self._import_cfg, "soft", width=130).pack(side="left", padx=(8, 0))

        # --- ao terminar a fila
        c = card(wrap)
        c.pack(fill="x", pady=6)
        s = ctk.CTkFrame(c, fg_color="transparent")
        s.pack(fill="x", padx=18, pady=16)
        lbl(s, "Ao terminar os downloads", bold=True).pack(anchor="w")
        lbl(s, "Vale para a fila inteira. Antes de desligar ou suspender, há 60 segundos para cancelar.",
            muted=True, size=12).pack(anchor="w", pady=(2, 8))
        menu(s, self.v_onfinish, list(ON_FINISH), width=230).pack(anchor="w")
        return page

    # ------------------------------------------------------------ página: ferramentas
    def _page_tools(self, parent):
        page = ctk.CTkFrame(parent, fg_color="transparent")
        wrap = ctk.CTkFrame(page, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=PAD_PAGE, pady=(18, 0))
        self._fit(page, wrap, pady=(18, 0))
        self._header(wrap, "Ferramentas", "Componentes usados pelo yt-dlp para funcionar bem.")
        c = card(wrap)
        c.pack(fill="x", pady=6)
        ctk.CTkLabel(c, textvariable=self.v_tools, justify="left", anchor="w", text_color=TXT,
                     font=font(12, family="Consolas" if IS_WIN else "monospace")).pack(fill="x", padx=18, pady=16)
        c2 = card(wrap)
        c2.pack(fill="x", pady=6)
        inner = ctk.CTkFrame(c2, fg_color="transparent")
        inner.pack(fill="x", padx=18, pady=16)
        self.pb_tools = ctk.CTkProgressBar(inner, height=10, corner_radius=5, progress_color=ACCENT, fg_color=FIELD)
        self.pb_tools.set(0)
        self.pb_tools.pack(fill="x")
        ctk.CTkLabel(inner, textvariable=self.v_tools_msg, text_color=MUTED, anchor="w").pack(fill="x", pady=(6, 10))
        self.tool_buttons = [
            btn(inner, "Baixar / atualizar ffmpeg", lambda: self._run_tool("ffmpeg"), "soft"),
            btn(inner, "Baixar Deno (necessário para o YouTube)", lambda: self._run_tool("deno"), "soft"),
            btn(inner, "Atualizar o yt-dlp (reinicie o programa depois)", lambda: self._run_tool("ytdlp"), "soft"),
        ]
        for b in self.tool_buttons:
            b.pack(fill="x", pady=4)
        btn(inner, "Abrir pasta das ferramentas", lambda: open_folder(BIN_DIR), "ghost").pack(fill="x", pady=4)

        c4 = card(wrap)
        c4.pack(fill="x", pady=6)
        extra = ctk.CTkFrame(c4, fg_color="transparent")
        extra.pack(fill="x", padx=18, pady=16)
        lbl(extra, "Extras", bold=True).pack(anchor="w")
        lbl(extra, "Converter um vídeo que já está no computador ou integrar com o menu de pastas do Windows.",
            muted=True, size=12).pack(anchor="w", pady=(2, 8))
        btn(extra, "Converter vídeo local para MP4 (WhatsApp)…", self._convert_local_dialog, "soft").pack(anchor="w", pady=4)
        rowb = ctk.CTkFrame(extra, fg_color="transparent")
        rowb.pack(anchor="w", pady=(4, 0))
        btn(rowb, "Adicionar ao menu de pastas", self._context_add, "soft", width=210).pack(side="left")
        btn(rowb, "Remover do menu", self._context_remove, "ghost", width=160).pack(side="left", padx=(8, 0))

        c3 = card(wrap)
        c3.pack(fill="x", pady=6)
        about = ctk.CTkFrame(c3, fg_color="transparent")
        about.pack(fill="x", padx=18, pady=16)
        lbl(about, f"{APP_NAME} v{APP_VERSION}  ·  software livre (licença MIT)", bold=True).pack(anchor="w")
        ctk.CTkLabel(about, text=ABOUT_TEXT, justify="left", anchor="w", text_color=MUTED, wraplength=760,
                     font=font(12)).pack(fill="x", pady=(6, 10))
        btn(about, "Licenças e créditos", self._about_dialog, "soft", width=190).pack(anchor="w")
        self._refresh_tools()
        return page

    def _about_dialog(self):
        """Mostra a licença do programa e os créditos/licenças de terceiros."""
        parts = []
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            for folder in (exe_dir(), resource_path(".")):
                path = os.path.join(folder, name)
                if os.path.isfile(path):
                    try:
                        with open(path, encoding="utf-8") as f:
                            parts.append(f.read().strip())
                    except OSError:
                        pass
                    break
        text = ("\n\n" + "─" * 60 + "\n\n").join(parts) or (
            "Os arquivos de licença não foram encontrados nesta instalação.\n"
            "Eles acompanham o código-fonte: LICENSE e THIRD_PARTY_NOTICES.md."
        )
        win = getattr(self, "about_win", None)
        if win is not None and win.winfo_exists():
            win.focus()
            return
        win = self.about_win = ctk.CTkToplevel(self, fg_color=BG)
        win.title("Licenças e créditos")
        win.geometry("820x600")
        win.transient(self)
        self.about_text = ctk.CTkTextbox(
            win, corner_radius=12, fg_color=CARD, border_width=1, border_color=BORDER, text_color=TXT, wrap="word",
            font=font(12),
        )
        self.about_text.pack(fill="both", expand=True, padx=18, pady=(18, 8))
        self.about_text.insert("1.0", text)
        self.about_text.configure(state="disabled")
        btn(win, "Fechar", win.destroy, "soft", width=110).pack(anchor="e", padx=18, pady=(0, 16))
        win.after(150, win.focus)

    # ------------------------------------------------------------ página: registro
    def _page_log(self, parent):
        page = ctk.CTkFrame(parent, fg_color="transparent")
        wrap = ctk.CTkFrame(page, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=PAD_PAGE, pady=(18, 22))
        self._fit(page, wrap, pady=(18, 22))
        self._header(wrap, "Registro", "Mensagens detalhadas do yt-dlp. Útil para entender erros.")
        bar = ctk.CTkFrame(wrap, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 8))
        btn(bar, "Limpar registro", self._clear_log, "soft", width=140).pack(side="left")
        self.txt_log = ctk.CTkTextbox(
            wrap, corner_radius=12, fg_color=CARD, border_width=1, border_color=BORDER, text_color=TXT,
            font=font(12, family="Consolas" if IS_WIN else "monospace"), wrap="word",
        )
        self.txt_log.pack(fill="both", expand=True)
        self.txt_log.configure(state="disabled")
        return page

    # ------------------------------------------------------------ pequenos handlers
    def _url(self):
        return normalize_url(self.ent_url.get())

    def _on_seg(self, label):
        self.v_mode.set(MODE_LABELS[label])
        self.v_plaudio.set(self.v_mode.get() == "audio")
        self.seg_mode.set(label)
        self._on_mode()
        self._update_estimate()

    def _on_pl_audio(self):
        label = "Só áudio" if self.v_plaudio.get() else "Vídeo + áudio"
        self.seg_mode.set(label)
        self._on_seg(label)

    def _pl_count(self):
        total = len(self.pl_index)
        if total:
            self.lbl_plcount.configure(text=f"{len(self.pl_items.selected())} de {total} selecionados", text_color=MUTED)
        else:
            self.lbl_plcount.configure(text="", text_color=MUTED)

    def _pl_apply(self):
        """Marca na lista os itens digitados (1-10, 15, 20-)."""
        if not self.pl_index:
            self.lbl_plcount.configure(text="Analise uma playlist primeiro.", text_color=RED)
            return
        text = self.v_plrange.get().strip()
        if not text:
            self.pl_items.select_all()
            self._pl_count()
            return
        nums, problems = parse_item_ranges(text, max(self.pl_index))
        where = {pos: i for i, pos in enumerate(self.pl_index)}
        self.pl_items.set_selected([where[n] for n in nums if n in where])
        self._pl_count()
        if problems:
            self.lbl_plcount.configure(text="; ".join(problems[:2]), text_color=RED)
        elif not nums:
            self.lbl_plcount.configure(text="Nenhum item encontrado nesse intervalo.", text_color=RED)

    def _on_mode(self):
        audio = self.v_mode.get() == "audio"
        self.om_quality.configure(state="disabled" if audio else "normal")
        self.om_container.configure(state="disabled" if audio else "normal")
        self.om_afmt.configure(state="normal" if audio else "disabled")
        self.om_aq.configure(state="normal" if audio else "disabled")

    def _set_theme(self, label):
        ctk.set_appearance_mode(THEMES.get(label, "system"))
        for pl in self.lists:
            pl.restyle()
        self._save_cfg()

    def _paste(self):
        try:
            text = self.clipboard_get().strip()
        except tk.TclError:
            return
        self.ent_url.delete(0, "end")
        self.ent_url.insert(0, text)

    def _choose_folder(self):
        folder = filedialog.askdirectory(initialdir=self.v_folder.get() or None)
        if folder:
            self.v_folder.set(folder)

    def _choose_cookies(self):
        path = filedialog.askopenfilename(filetypes=[("cookies.txt", "*.txt"), ("Todos", "*.*")])
        if path:
            self.v_cookiefile.set(path)

    # ------------------------------------------------------------ ajuda de cookies
    def _on_browser_pick(self, _value=None):
        """Mostra embaixo do menu se o navegador escolhido deixa ler os cookies (DPAPI)."""
        self._save_cfg()
        self._refresh_cookie_hint()

    def _refresh_cookie_hint(self):
        if not getattr(self, "lbl_ckhint", None):
            return
        kind, text = browser_cookie_hint(self.v_browser.get())
        color = {"ok": TXT, "warn": RED, "off": MUTED}.get(kind, MUTED)
        self.lbl_ckhint.configure(text=text, text_color=color)

    def _test_cookies_dialog(self):
        """Janela para testar se os cookies atuais dão acesso ao site que recusou o link."""
        win = getattr(self, "ck_win", None)
        if win is not None and win.winfo_exists():
            win.focus()
            return
        win = self.ck_win = ctk.CTkToplevel(self, fg_color=BG)
        win.title("Testar acesso ao site")
        win.geometry("620x430")
        win.transient(self)
        inner = ctk.CTkFrame(win, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=18, pady=16)
        lbl(inner, "Testar acesso ao site", bold=True, size=17).pack(anchor="w")
        lbl(inner, "O programa tenta ler o vídeo com os cookies atuais e diz se o site liberou.",
            muted=True, size=12, wraplength=560, justify="left").pack(anchor="w", pady=(2, 8))
        self.v_ckurl = tk.StringVar(value=self._url() or (self.info or {}).get("webpage_url", ""))
        rowf = ctk.CTkFrame(inner, fg_color="transparent")
        rowf.pack(fill="x")
        rowf.columnconfigure(0, weight=1)
        entry(rowf, self.v_ckurl).grid(row=0, column=0, sticky="ew")
        self.btn_cktest = btn(rowf, "Testar", self._run_cookie_test, "primary", width=110)
        self.btn_cktest.grid(row=0, column=1, padx=(8, 0))
        self.lbl_ckresult = lbl(inner, "", size=13, wraplength=560, justify="left", anchor="nw")
        self.lbl_ckresult.pack(fill="both", expand=True, pady=(10, 0))
        btn(inner, "Fechar", win.destroy, "ghost", width=100).pack(anchor="e", pady=(6, 0))
        win.after(150, win.focus)

    def _run_cookie_test(self):
        url = normalize_url(self.v_ckurl.get())
        if not url:
            messagebox.showwarning("Atenção", "Cole o link do vídeo primeiro.")
            return
        try:
            opts = self._base_opts()
        except Exception as exc:  # noqa: BLE001
            self.lbl_ckresult.configure(text=short(str(exc), 200), text_color=RED)
            return
        opts.update({"skip_download": True, "noplaylist": True})
        self.btn_cktest.configure(state="disabled", text="Testando…")
        self.lbl_ckresult.configure(text="Tentando ler o vídeo…", text_color=MUTED)
        threading.Thread(target=self._cookie_test_worker, args=(url, opts), daemon=True).start()

    def _cookie_test_worker(self, url, opts):
        def tentar(o):
            with yt_dlp.YoutubeDL(o) as ydl:
                return ydl.sanitize_info(ydl.extract_info(url, download=False)) or {}

        try:
            info = tentar(opts)
        except Exception as exc:  # noqa: BLE001
            target = impersonate_target()
            if target and needs_impersonate_retry(url, exc):
                try:
                    info = tentar(dict(opts, impersonate=target))
                except Exception as exc2:  # noqa: BLE001
                    self.q.put(("cookietest", False, str(exc2)))
                    return
            else:
                self.q.put(("cookietest", False, str(exc)))
                return
        self.q.put(("cookietest", True, str(info.get("title") or "vídeo")))

    def _on_cookie_test(self, msg):
        ok, detail = bool(msg[1]), str(msg[2])
        if getattr(self, "btn_cktest", None) is None or not self.btn_cktest.winfo_exists():
            return
        self.btn_cktest.configure(state="normal", text="Testar")
        if ok:
            self.lbl_ckresult.configure(
                text=f"✅ Liberou: “{short(detail, 70)}”. Os cookies atuais funcionam para este site.",
                text_color=TXT,
            )
            self._log(f"Teste de cookies: acesso liberado ({detail})")
            return
        text = friendly_error(detail)
        if cookie_error(detail):
            text += "\n\n" + COOKIE_HELP
        else:
            kind, hint = browser_cookie_hint(self.v_browser.get())
            if kind == "warn":
                text += "\n\n" + hint
        self.lbl_ckresult.configure(text="❌ " + text, text_color=RED)
        self._log("Teste de cookies: falhou — " + clean_error(detail))

    def _cookies_help_dialog(self):
        """Passo a passo para exportar um cookies.txt, com botões para abrir a extensão."""
        win = getattr(self, "ckhelp_win", None)
        if win is not None and win.winfo_exists():
            win.focus()
            return
        win = self.ckhelp_win = ctk.CTkToplevel(self, fg_color=BG)
        win.title("Como exportar cookies.txt")
        win.geometry("660x520")
        win.transient(self)
        box = ctk.CTkFrame(win, fg_color="transparent")
        box.pack(fill="both", expand=True, padx=18, pady=16)
        lbl(box, "Como exportar cookies.txt", bold=True, size=17).pack(anchor="w", pady=(0, 8))
        txtw = ctk.CTkTextbox(box, corner_radius=12, fg_color=CARD, border_width=1, border_color=BORDER,
                              text_color=TXT, wrap="word", font=font(13))
        txtw.pack(fill="both", expand=True)
        txtw.insert("1.0", COOKIE_STEPS)
        txtw.configure(state="disabled")
        self.ckhelp_txt = txtw
        links = ctk.CTkFrame(box, fg_color="transparent")
        links.pack(fill="x", pady=(10, 0))
        btn(links, "Abrir extensão no Chrome/Edge", lambda: webbrowser.open(COOKIES_EXT_CHROME), "soft").pack(side="left")
        btn(links, "Abrir no Firefox", lambda: webbrowser.open(COOKIES_EXT_FIREFOX), "soft").pack(side="left", padx=(8, 0))
        btn(links, "Fechar", win.destroy, "ghost", width=90).pack(side="right")
        win.after(150, win.focus)

    def _log(self, msg):
        text = str(msg).rstrip() + "\n"
        if "log" not in self.page_ready:  # a aba Registro é montada só quando aberta
            self.log_backlog.append(text)
            del self.log_backlog[:-800]
            return
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", text)
        lines = int(self.txt_log.index("end-1c").split(".")[0])
        if lines > 1000:
            self.txt_log.delete("1.0", f"{lines - 800}.0")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _flush_log(self):
        """Passa para a aba Registro o que foi recebido antes dela existir."""
        if not self.log_backlog or not getattr(self, "txt_log", None):
            return
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", "".join(self.log_backlog))
        self.log_backlog.clear()
        lines = int(self.txt_log.index("end-1c").split(".")[0])
        if lines > 1000:
            self.txt_log.delete("1.0", f"{lines - 800}.0")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _clear_log(self):
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

    def _startup_check(self):
        if not ffmpeg_location():
            self._log("Aviso: ffmpeg não encontrado. Abra Ferramentas para instalar (necessário para juntar vídeo+áudio e converter).")
            if IS_WIN and messagebox.askyesno(
                "Componente necessário",
                "O ffmpeg não foi encontrado. Ele é necessário para juntar vídeo e áudio, converter para MP3 etc.\n\n"
                "Abrir as Ferramentas para baixá-lo agora?",
            ):
                self._show("tools")
        if not detect_js_runtime():
            self._log("Dica: para o YouTube funcionar é preciso um runtime JavaScript (Deno ou Node). Veja Ferramentas.")

    def _save_cfg(self):
        self.cfg.update(
            folder=self.v_folder.get(), mode=self.v_mode.get(), container=self.v_container.get(),
            audio_fmt=self.v_afmt.get(), audio_q=self.v_aq.get(), template=self.v_template.get(),
            playlist_folder=self.v_plfolder.get(), browser=self.v_browser.get(), cookiefile=self.v_cookiefile.get(),
            proxy=self.v_proxy.get(), limit=self.v_limit.get(), meta=self.v_meta.get(), thumb=self.v_thumb.get(),
            overwrite=self.v_overwrite.get(), theme=self.v_theme.get(), auto_update=self.v_autoupdate.get(),
            auto_ytdlp=self.v_auto_ytdlp.get(), notify=self.v_notify.get(), on_finish=self.v_onfinish.get(),
            parallel=self._parallel_value(), sound=self.v_sound.get(), loudnorm=self.v_loudnorm.get(),
            tray=self.v_tray.get(),
        )
        save_settings(self.cfg)

    def _parallel_value(self):
        """Quantos downloads ao mesmo tempo (1 a 3), a partir do rótulo escolhido."""
        for n, label in PARALLEL_LABELS.items():
            if self.v_parallel.get() == label:
                return n
        return 1

    def _workers_alive(self):
        return any(w.is_alive() for w in self.workers)

    def _on_close(self):
        if self._workers_alive():
            if not messagebox.askyesno("Sair", "Há downloads em andamento. Cancelar e sair?"):
                return
            self.cancel.set()
        self._cancel_power_off(quiet=True)  # sair do programa cancela um desligamento agendado
        self._save_cfg()
        self.destroy()

    # ------------------------------------------------------------ preferências: exportar/importar
    def _export_cfg(self):
        path = filedialog.asksaveasfilename(
            title="Exportar configurações", defaultextension=".json",
            filetypes=[("Configurações do VibeGrap", "*.json")],
            initialfile="vibegrap-config.json",
        )
        if not path:
            return
        try:
            export_settings_file(self.cfg, path)
            self.v_status.set("Configurações exportadas.")
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Exportar", f"Não foi possível salvar:\n{exc}")

    def _import_cfg(self):
        path = filedialog.askopenfilename(
            title="Importar configurações",
            filetypes=[("Configurações do VibeGrap", "*.json"), ("Todos os arquivos", "*.*")],
        )
        if not path:
            return
        cfg, err = read_settings_file(path)
        if err:
            messagebox.showerror("Importar", err)
            return
        if messagebox.askyesno("Importar", "Substituir as preferências atuais pelas do arquivo?"):
            self._apply_settings(cfg)

    def _apply_settings(self, cfg):
        """Leva um dicionário de configurações para a tela e salva."""
        theme = cfg["theme"] if cfg["theme"] in THEMES else "Sistema"
        self.v_folder.set(cfg["folder"])
        self.v_theme.set(theme)
        self.v_browser.set(cfg["browser"] if cfg["browser"] in BROWSERS else "Nenhum")
        self.v_template.set(cfg["template"] if cfg["template"] in TEMPLATES else "Título")
        self.v_onfinish.set(cfg["on_finish"] if cfg["on_finish"] in ON_FINISH else ON_FINISH[0])
        self.v_parallel.set(PARALLEL_LABELS[cfg["parallel"] if cfg["parallel"] in PARALLEL_LABELS else 1])
        self.v_container.set(cfg["container"] if cfg["container"] in CONTAINERS else "mp4")
        self.v_afmt.set(cfg["audio_fmt"] if cfg["audio_fmt"] in AUDIO_FORMATS else "mp3")
        self.v_aq.set(cfg["audio_q"])
        self.v_plfolder.set(cfg["playlist_folder"])
        self.v_limit.set(cfg["limit"])
        self.v_proxy.set(cfg["proxy"])
        self.v_cookiefile.set(cfg["cookiefile"])
        self.v_meta.set(cfg["meta"])
        self.v_thumb.set(cfg["thumb"])
        self.v_overwrite.set(cfg["overwrite"])
        self.v_autoupdate.set(cfg["auto_update"])
        self.v_auto_ytdlp.set(cfg["auto_ytdlp"])
        self.v_notify.set(cfg["notify"])
        self.v_sound.set(cfg["sound"])
        self.v_loudnorm.set(cfg["loudnorm"])
        self.v_tray.set(cfg["tray"] if IS_WIN else False)
        mode = cfg["mode"] if cfg["mode"] in ("audio", "video") else "video"
        self.v_mode.set(mode)
        self.seg_mode.set("Só áudio" if mode == "audio" else "Vídeo + áudio")
        self.v_plaudio.set(mode == "audio")
        ctk.set_appearance_mode(THEMES.get(theme, "system"))
        for pl in self.lists:
            pl.restyle()
        self._save_cfg()
        self._on_mode()
        if getattr(self, "lbl_ckhint", None) is not None:
            self._refresh_cookie_hint()
        self._toggle_tray()
        self.v_status.set("Configurações importadas.")

    # ------------------------------------------------------------ bandeja (Windows)
    def _toggle_tray(self):
        if not self.v_tray.get():
            self._stop_tray()
            return
        if not IS_WIN:
            self.v_tray.set(False)
            self._save_cfg()
            messagebox.showinfo("Bandeja", "A bandeja só está disponível no Windows.")
            return
        self._start_tray()

    def _start_tray(self):
        if self.tray is not None:
            return
        self.tray = TrayIcon(
            resource_path("assets/VibeGrap_icon.ico"), "VibeGrap",
            on_open=lambda: setattr(self, "tray_open_requested", True),
            on_quit=lambda: setattr(self, "tray_quit_requested", True),
        )
        if not self.tray.ok():
            err = self.tray.error
            self.tray = None
            self.v_tray.set(False)
            self._save_cfg()
            messagebox.showerror("Bandeja", "Não foi possível criar o ícone na bandeja.\n\n" + (err or ""))

    def _stop_tray(self):
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        try:
            if self.state() == "withdrawn":
                self.deiconify()
        except Exception:  # noqa: BLE001
            pass

    def _on_unmap(self, _event=None):
        if not self.v_tray.get() or self.tray is None:
            return
        try:
            if self.state() == "iconic":
                self.after(150, self._hide_to_tray)
        except Exception:  # noqa: BLE001
            pass

    def _hide_to_tray(self):
        try:
            if self.v_tray.get() and self.tray is not None and self.state() == "iconic":
                self.withdraw()
        except Exception:  # noqa: BLE001
            pass

    def _tray_open(self):
        try:
            self.deiconify()
            self.state("normal")
            self.lift()
            self.focus_force()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ menu de pastas do Windows
    def _context_add(self):
        exe = sys.executable
        script = None if FROZEN else os.path.abspath(__file__)
        err = set_context_menu(True, exe, script)
        if err:
            messagebox.showerror("Menu de pastas", err)
        else:
            messagebox.showinfo(
                "Menu de pastas",
                'Pronto. Clique com o botão direito numa pasta e escolha "Baixar com VibeGrap".',
            )

    def _context_remove(self):
        err = set_context_menu(False)
        if err:
            messagebox.showerror("Menu de pastas", err)
        else:
            self.v_status.set("Menu de pastas removido.")

    # ------------------------------------------------------------ conversor local
    def _convert_local_dialog(self):
        if not ffmpeg_location():
            messagebox.showwarning("Converter", "O ffmpeg não foi encontrado. Use “Baixar / atualizar ffmpeg” acima.")
            return
        paths = filedialog.askopenfilenames(
            title="Escolha os vídeos para converter",
            filetypes=[("Vídeos", "*.mp4 *.mkv *.webm *.mov *.avi *.m4v *.ts *.flv"), ("Todos os arquivos", "*.*")],
        )
        if not paths:
            return
        self.v_status.set("Convertendo vídeos…")
        threading.Thread(target=self._convert_local_worker, args=(list(paths),), daemon=True).start()

    def _convert_local_worker(self, paths):
        ok = fail = 0
        for path in paths:
            name = os.path.basename(path)
            try:
                if path.lower().endswith(".mp4"):
                    changed, msg = make_whatsapp_compatible(path, log=lambda s: self.q.put(("log", s)))
                    ok += 1
                    self.q.put(("log", f"{name}: {msg or 'já estava no formato do WhatsApp.'}"))
                else:
                    dest, err = convert_local_to_mp4(path)
                    if dest:
                        ok += 1
                        self.q.put(("log", f"{name}: convertido para {os.path.basename(dest)}."))
                    else:
                        fail += 1
                        self.q.put(("log", f"{name}: {err}"))
            except Exception as exc:  # noqa: BLE001
                fail += 1
                self.q.put(("log", f"{name}: {exc}"))
        self.q.put(("status", f"Conversão local: {ok} ok, {fail} com problema."))

    # ------------------------------------------------------------ busca no YouTube
    def _search_dialog(self):
        win = getattr(self, "search_win", None)
        if win is not None and win.winfo_exists():
            win.focus()
            return
        win = self.search_win = ctk.CTkToplevel(self, fg_color=BG)
        win.title("Buscar no YouTube")
        win.geometry("660x520")
        win.transient(self)
        top = ctk.CTkFrame(win, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(16, 8))
        top.columnconfigure(0, weight=1)
        self.search_entry = entry(top, placeholder_text="ex.: documentário sobre o oceano")
        self.search_entry.grid(row=0, column=0, sticky="ew")
        self.search_entry.bind("<Return>", lambda _e: self._search_start(win))
        btn(top, "Buscar", lambda: self._search_start(win), "primary", width=100).grid(row=0, column=1, padx=(8, 0))
        self.search_status = lbl(win, "Digite um termo para ver os 10 primeiros resultados do YouTube.",
                                 muted=True, size=12, anchor="w")
        self.search_status.pack(fill="x", padx=18)
        self.search_list = ctk.CTkScrollableFrame(win, fg_color="transparent", corner_radius=0)
        self.search_list.pack(fill="both", expand=True, padx=10, pady=8)
        btn(win, "Fechar", win.destroy, "soft", width=110).pack(anchor="e", padx=16, pady=(0, 12))
        win.after(150, lambda: self.search_entry.focus_set())

    def _search_start(self, win):
        term = self.search_entry.get().strip()
        if not term:
            self.search_status.configure(text="Digite o que quer procurar.")
            return
        for w in self.search_list.winfo_children():
            w.destroy()
        self.search_status.configure(text="Buscando…")
        threading.Thread(target=self._search_worker, args=(win, term), daemon=True).start()

    def _search_worker(self, win, term):
        try:
            opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True,
                    "noprogress": True, "socket_timeout": 20}
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch10:{term}", download=False) or {}
            entries = [e for e in (info.get("entries") or []) if e]
            self.q.put(("search", win, entries, ""))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("search", win, [], friendly_error(clean_error(exc))))

    def _search_done(self, win, entries, error):
        if win is None:
            return
        try:
            if not win.winfo_exists():
                return
        except Exception:  # noqa: BLE001
            return
        for w in self.search_list.winfo_children():
            w.destroy()
        if error:
            self.search_status.configure(text=error)
            return
        if not entries:
            self.search_status.configure(text="Nenhum resultado. Tente outras palavras.")
            return
        self.search_status.configure(text=f"{len(entries)} resultado(s). Clique em um para analisar.")
        for e in entries[:10]:
            url = e.get("url") or e.get("webpage_url") or ""
            if not url.startswith("http"):
                url = f"https://www.youtube.com/watch?v={e.get('id')}"
            parts = [short(e.get("title") or url, 70)]
            who = e.get("uploader") or e.get("channel")
            if who:
                parts.append(short(who, 24))
            if e.get("duration"):
                parts.append(fmt_dur(e["duration"]))
            b = ctk.CTkButton(
                self.search_list, text="  ·  ".join(parts), anchor="w", height=42, corner_radius=10,
                fg_color="transparent", hover_color=SOFT_H, text_color=TXT, font=font(12),
                command=lambda u=url: self._search_pick(win, u),
            )
            b.pack(fill="x", pady=2)

    def _search_pick(self, win, url):
        if not url:
            return
        try:
            win.destroy()
        except Exception:  # noqa: BLE001
            pass
        self.ent_url.delete(0, "end")
        self.ent_url.insert(0, url)
        self._analyze()

    def _on_parallel_change(self, _value=None):
        self._save_cfg()
        self._scale_workers()

    def _scale_workers(self):
        """Ajusta a fila em andamento: subir o número de downloads começa mais um worker na hora."""
        if not self.running:
            return
        want = self._parallel_value()
        alive = [w for w in self.workers if w.is_alive()]
        extra = want - len(alive)
        if extra <= 0:
            self.v_status.set(f"Vale para a próxima fila ({want} ao mesmo tempo).")
            return
        with self.lock:
            self.run_active += extra
            self.run_parallel = want
        for _ in range(extra):
            t = threading.Thread(target=self._worker, daemon=True)
            self.workers.append(t)
            t.start()
        self.v_status.set(f"Agora com {want} downloads ao mesmo tempo.")

    # ------------------------------------------------------------ reordenar a fila
    def _move_item(self, iid, delta):
        with self.lock:
            it = self.items.get(iid)
            if not it or it["status"] != "Aguardando" or iid not in self.order:
                return
            i = self.order.index(iid)
            j = i + delta
            if not 0 <= j < len(self.order):
                return
            self.order[i], self.order[j] = self.order[j], self.order[i]
        self._repack_queue()

    def _repack_queue(self):
        for iid in self.order:
            self.items[iid]["row"].pack_forget()
        for iid in self.order:
            self.items[iid]["row"].pack(fill="x", pady=5, padx=2)

    # ------------------------------------------------------------ opções comuns
    def _base_opts(self):
        opts = {
            "quiet": True,
            "no_warnings": False,
            "noprogress": True,
            "logger": QLogger(self.q),
            "concurrent_fragment_downloads": 4,
            "socket_timeout": 30,
        }
        loc = ffmpeg_location()
        if loc:
            opts["ffmpeg_location"] = loc
        js = detect_js_runtime()
        if js:
            opts["js_runtimes"] = {js[0]: {"path": js[1]}}
        proxy = self.v_proxy.get().strip()
        if proxy:
            opts["proxy"] = proxy
        cookiefile = self.v_cookiefile.get().strip()
        browser = self.v_browser.get()
        if cookiefile and os.path.isfile(cookiefile):
            opts["cookiefile"] = cookiefile
        elif browser and browser != "Nenhum":
            opts["cookiesfrombrowser"] = (browser,)
        return opts

    # ------------------------------------------------------------ análise
    def _analyze(self):
        url = self._url()
        if not url:
            messagebox.showwarning("Atenção", "Cole um link primeiro.")
            return
        self.analyze_try += 1
        self.analyzing = True
        self.btn_analyze.configure(state="disabled", text="Analisando…")
        self.lbl_title.configure(text="Analisando o link…")
        self.lbl_meta.configure(text="Pode levar alguns segundos.")
        self.lbl_stats.configure(text="")
        try:
            opts = self._base_opts()
        except Exception as exc:  # noqa: BLE001
            self._analyze_recover(exc)
            return
        opts.update({"skip_download": True, "extract_flat": "in_playlist", "noplaylist": not self.v_playlist.get()})
        threading.Thread(target=self._analyze_worker, args=(url, opts, self.analyze_try), daemon=True).start()

    def _analyze_worker(self, url, opts, attempt=0):
        def extrair(o):
            with yt_dlp.YoutubeDL(o) as ydl:
                return ydl.sanitize_info(ydl.extract_info(url, download=False))

        try:
            info = extrair(opts)
        except Exception as exc:  # noqa: BLE001
            target = impersonate_target()
            if not target or not needs_impersonate_retry(url, exc):
                self.q.put(("info_error", url, str(exc), attempt))
                return
            self.q.put(("log", f"Falhou: {clean_error(exc)}"))
            self.q.put(("log", f"O Facebook recusou o acesso; analisando de novo como navegador ({target})..."))
            try:
                info = extrair(dict(opts, impersonate=target))
            except Exception as exc2:  # noqa: BLE001
                self.q.put(("info_error", url, str(exc2), attempt))
                return
        self.q.put(("info", url, info, attempt))

    def _analyze_recover(self, exc):
        """A análise não pôde ser mostrada (erro interno): destrava a tela em vez de ficar em “Analisando…”."""
        self.analyzing = False
        self.btn_analyze.configure(state="normal", text="Analisar")
        self.lbl_title.configure(text="Falha ao analisar o link.")
        self.lbl_meta.configure(text=short(str(exc), 160) or "Erro interno na interface.")
        self.v_status.set("Erro interno na interface. Veja a aba Registro.")
        self._log(f"Erro interno ao analisar: {exc}")
        messagebox.showerror(
            "Não foi possível analisar",
            "A análise não pôde ser mostrada por um erro interno:\n\n"
            f"{short(str(exc), 220)}\n\nTente analisar de novo. Se repetir, veja as últimas linhas da aba Registro.",
        )

    def _fetch_thumb(self, url):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = resp.read(5_000_000)
            self.q.put(("thumb", url, data))
        except Exception:
            pass

    def _thumb_placeholder(self):
        """Imagem transparente que nunca é descartada: o rótulo sempre aponta para uma imagem viva."""
        if self.thumb_ph is None and Image is not None:
            empty = Image.new("RGBA", (176, 99), (0, 0, 0, 0))
            self.thumb_ph = ctk.CTkImage(light_image=empty, dark_image=empty, size=(176, 99))
        return self.thumb_ph

    def _thumb_clear(self):
        """Volta para “Sem miniatura” sem deixar o rótulo com uma imagem já apagada.

        O CTkLabel não remove a imagem do Tk quando recebe image=None. Se a imagem antiga for
        descartada, o próximo configure() estoura “image ... doesn't exist” e a análise trava."""
        ph = self._thumb_placeholder()
        try:
            self.lbl_thumb.configure(image=ph, text="Sem\nminiatura")
        except tk.TclError:
            # rótulo preso a uma imagem apagada: limpa direto no widget do Tk e tenta de novo
            self.lbl_thumb._label.configure(image="")
            self.lbl_thumb.configure(image=ph, text="Sem\nminiatura")
        self.thumb_img = None

    def _set_thumb(self, data):
        if Image is None:
            return
        try:
            img = Image.open(io.BytesIO(data)).convert("RGB")
            img = ImageOps.fit(img, (352, 198), Image.LANCZOS)
            thumb = ctk.CTkImage(light_image=img, dark_image=img, size=(176, 99))
            self.lbl_thumb.configure(image=thumb, text="")
            self.thumb_img = thumb  # só solta a antiga depois de a tela apontar para a nova
        except Exception:  # noqa: BLE001
            self._thumb_clear()

    def _show_audio_box(self, show, with_list=True):
        """A lista de faixas só aparece quando há escolha (mais de uma); a aba acompanha a altura.

        Em playlists não há faixas para listar, mas o campo de idioma preferido continua útil,
        então o cartão aparece com uma nota no lugar da lista."""
        if not getattr(self, "audio_box", None):
            return
        if not show:
            self.audio_box.pack_forget()
            self.tabs.configure(height=TAB_H_SEM_AUDIO)
            return
        if not self.audio_box.winfo_manager():
            self.audio_box.pack(fill="x")
        if with_list:
            self.audio_note.grid_remove()
            self.pl_audio.grid()
            self.tabs.configure(height=TAB_H_AUDIO)
        else:
            self.pl_audio.grid_remove()
            self.audio_note.grid()
            self.tabs.configure(height=TAB_H_AUDIO)

    def _on_info(self, url, info, attempt=None):
        if attempt is not None and attempt != self.analyze_try:
            return  # resposta de uma análise antiga: a atual ainda está valendo
        self.btn_analyze.configure(state="normal", text="Analisar")
        if not info:
            self.analyzing = False
            self.lbl_title.configure(text="Não foi possível obter informações desse link.")
            return
        self.info = info
        self.analyzed_url = url
        self.pl_audio.clear()
        self.pl_subs.clear()
        self.pl_items.clear()
        self.audio_langs, self.sub_items, self.pl_index = [], [], []
        self._pl_count()
        self._thumb_clear()
        thumb = info.get("thumbnail")
        if thumb and Image is not None:
            threading.Thread(target=self._fetch_thumb, args=(thumb,), daemon=True).start()

        if info.get("_type") == "playlist":
            self._fill_playlist(info)
            self._show_audio_box(True, with_list=False)
        else:
            self._fill_single(info)
            self._show_audio_box(len(self.audio_langs) >= 2)
        self.analyzing = False

    def _fill_single(self, info):
        formats = info.get("formats") or []
        heights = sorted({f["height"] for f in formats if f.get("height") and f.get("vcodec") != "none"}, reverse=True)
        self.om_quality.configure(values=[BEST] + [f"{h}p" for h in heights])
        self.v_quality.set(BEST)

        tracks = {}
        for f in formats:
            if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none") and f.get("language"):
                lang = f["language"]
                abr = f.get("abr") or 0
                if lang not in tracks or abr > tracks[lang][0]:
                    tracks[lang] = (abr, f.get("format_note") or "")
        labels = []
        for lang in sorted(tracks):
            note = re.sub(r",\s*(ultralow|low|medium|high)\s*$", "", tracks[lang][1])
            self.audio_langs.append(lang)
            labels.append(f"{lang}  —  {note}" if note else lang)
        self.pl_audio.set(labels)
        if len(tracks) >= 2:
            self.v_audio_hint.set(
                f"{len(tracks)} faixas de áudio encontradas. Clique nas que quiser (várias é possível). "
                "Nada selecionado = faixa padrão."
            )
        elif len(tracks) == 1:
            self.v_audio_hint.set("Esta fonte tem apenas uma faixa de áudio com idioma identificado.")
        else:
            self.v_audio_hint.set("Esta fonte não separa faixas de áudio por idioma (será usada a padrão).")

        subs = info.get("subtitles") or {}
        auto = info.get("automatic_captions") or {}
        sub_labels = []
        for lang in sorted(subs):
            if lang == "live_chat":
                continue
            name = (subs[lang][0].get("name") if subs[lang] else "") or ""
            self.sub_items.append((lang, False))
            sub_labels.append(f"{lang}  —  {name}" if name else lang)
        for lang in sorted(auto):
            name = (auto[lang][0].get("name") if auto[lang] else "") or ""
            self.sub_items.append((lang, True))
            sub_labels.append(f"{lang}  —  {name} (automática)" if name else f"{lang}  (automática)")
        self.pl_subs.set(sub_labels)

        self.lbl_title.configure(text=short(info.get("title") or "(sem título)", 140))
        bits = [info.get("uploader") or info.get("channel") or "", fmt_dur(info.get("duration")) if info.get("duration") else ""]
        if info.get("is_live"):
            bits.append("AO VIVO")
        self.lbl_meta.configure(text="  ·  ".join(b for b in bits if b) or " ")
        self._stats_base = f"{len(heights)} qualidades  ·  {len(tracks)} faixas de áudio  ·  {len(sub_labels)} legendas"
        self._update_estimate()

    def _fill_playlist(self, info):
        self.om_quality.configure(values=GENERIC_QUALITIES)
        self.v_quality.set(BEST)
        labels = []
        for pos, entry_ in enumerate(info.get("entries") or [], 1):
            if not entry_:
                continue
            title = entry_.get("title") or entry_.get("url") or entry_.get("id") or "(sem título)"
            self.pl_index.append(pos)
            labels.append(f"{pos:>3}. {title}")
        self.pl_items.set(labels)
        self.v_plrange.set("")
        self.pl_items.select_all()
        self._pl_count()
        self.v_audio_hint.set("Playlist: use o campo de idioma preferido ao lado (vale para todos os vídeos).")
        self.lbl_title.configure(text=short("Playlist: " + (info.get("title") or "(sem título)"), 140))
        self.lbl_meta.configure(text=f"{len(self.pl_index)} itens  ·  escolha quais baixar na aba “Playlist e trecho”")
        self.lbl_stats.configure(text="")
        self._stats_base = ""
        self.tabs.set("Playlist e trecho")

    def _update_estimate(self):
        """Atualiza o tamanho estimado mostrado no cartão do vídeo."""
        info = self.info
        if not info or info.get("_type") == "playlist" or self._url() != self.analyzed_url:
            return
        _mode, _h, _exact, _prefix, fmt, multi = self._format_choice(info, bool(ffmpeg_location()))
        size = estimate_size(info, fmt, multi)
        base = getattr(self, "_stats_base", "")
        extra = f"Tamanho estimado: ~{fmt_size(size)}" if size else "Tamanho estimado: indisponível para este link"
        self.lbl_stats.configure(text=f"{base}\n{extra}" if base else extra)

    # ------------------------------------------------------------ montar um item da fila
    def _format_choice(self, info, have_ff):
        mode = self.v_mode.get()
        m = re.match(r"(\d+)p", self.v_quality.get())
        height = int(m.group(1)) if m else None
        exact = [self.audio_langs[i] for i in self.pl_audio.selected() if i < len(self.audio_langs)] if info else []
        prefix = self.v_lang.get().strip()
        fmt, multi = build_format(mode, height, exact, prefix, can_merge=have_ff)
        return mode, height, exact, prefix, fmt, multi

    def _build_item(self, url):
        """Lê as opções da tela e devolve um item da fila (ou None se algo estiver inválido)."""
        info = self.info if (self.info and url == self.analyzed_url) else None
        is_playlist = bool(info and info.get("_type") == "playlist")
        have_ff = bool(ffmpeg_location())

        if not have_ff and not self.warned_ffmpeg:
            self.warned_ffmpeg = True
            if IS_WIN and messagebox.askyesno(
                "ffmpeg não encontrado",
                "Sem o ffmpeg não é possível juntar vídeo+áudio, converter áudio, embutir legendas/capa.\n"
                "Abrir as Ferramentas para baixá-lo agora?",
            ):
                self._show("tools")
                return None

        mode, height, exact, prefix, fmt, multi = self._format_choice(info, have_ff)
        qtxt = self.v_quality.get()

        opts = self._base_opts()
        opts["format"] = fmt
        folder = self.v_folder.get().strip()
        if not folder:
            messagebox.showwarning("Atenção", "Escolha a pasta de destino.")
            return None
        opts["paths"] = {"home": folder}
        opts["outtmpl"] = build_outtmpl(self.v_template.get(), self.v_plfolder.get(), is_playlist)
        opts["noplaylist"] = not self.v_playlist.get() and not is_playlist
        opts["windowsfilenames"] = IS_WIN
        opts["trim_file_name"] = 150
        opts["overwrites"] = True if self.v_overwrite.get() else None
        if is_playlist:
            opts["ignoreerrors"] = True
            if self.pl_index:
                sel = [self.pl_index[i] for i in self.pl_items.selected() if i < len(self.pl_index)]
                if not sel:
                    messagebox.showwarning("Atenção", "Selecione pelo menos um item da playlist.")
                    return None
                if len(sel) < len(self.pl_index):
                    opts["playlist_items"] = compress_items(sel)

        pps = []
        notes = []
        compat = False  # MP4 de vídeo: depois do download garantimos H.264/AAC (WhatsApp)

        after = parse_date_arg(self.v_dateafter.get())
        before = parse_date_arg(self.v_datebefore.get())
        if after is None or before is None:
            messagebox.showwarning("Atenção", "Data inválida. Use AAAA-MM-DD (ex.: 2025-01-31).")
            return None
        if is_playlist and (after or before):
            if after:
                opts["dateafter"] = after
            if before:
                opts["datebefore"] = before
            notes.append(f"data {after or 'início'}→{before or 'hoje'}")

        # --- áudio / vídeo
        if mode == "audio":
            codec = self.v_afmt.get()
            codec = "best" if codec == "original" else codec
            if have_ff:
                pp = {"key": "FFmpegExtractAudio", "preferredcodec": codec}
                if codec in ("mp3", "m4a", "opus"):
                    pp["preferredquality"] = self.v_aq.get()
                pps.append(pp)
                if self.v_loudnorm.get():
                    # só o conversor de áudio recebe o filtro (a junção de vídeo não pode re-encodar)
                    opts["postprocessor_args"] = {"extractaudio+ffmpeg": ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"]}
                    notes.append("volume normalizado")
            else:
                self._log("Aviso: sem ffmpeg, o áudio será salvo no formato original (sem conversão).")
            notes.append("Áudio " + (codec.upper() if codec != "best" else "original"))
        else:
            container = self.v_container.get()
            if multi and container != "mkv":
                container = "mkv"
                self._log("Várias faixas de áudio: contêiner alterado para MKV.")
            opts["merge_output_format"] = container
            compat = bool(have_ff and container == "mp4")
            if compat:
                notes.append(f"{qtxt if height else 'Melhor'} MP4 (H.264/AAC)")
            else:
                notes.append(f"{qtxt if height else 'Melhor'} {container.upper()}")
        if multi:
            opts["allow_multiple_audio_streams"] = True
        if exact:
            notes.append("áudio: " + ",".join(exact))
        elif prefix:
            notes.append(f"áudio: {prefix}*")

        # --- legendas
        sub_langs, want_manual, want_auto = [], False, False
        if info and not is_playlist:
            for i in self.pl_subs.selected():
                if i >= len(self.sub_items):
                    continue
                lang, is_auto = self.sub_items[i]
                sub_langs.append(lang)
                want_auto = want_auto or is_auto
                want_manual = want_manual or not is_auto
        typed = [s.strip() for s in self.v_subtxt.get().split(",") if s.strip()]
        for s in typed:
            if s not in sub_langs:
                sub_langs.append(s)
        if typed:
            want_manual = want_auto = True
        if sub_langs:
            opts["subtitleslangs"] = sub_langs
            opts["writesubtitles"] = want_manual
            opts["writeautomaticsub"] = want_auto
            opts["subtitlesformat"] = "srt/best"
            notes.append("legendas: " + ",".join(sub_langs[:3]) + ("…" if len(sub_langs) > 3 else ""))
            if have_ff:
                pps.append({"key": "FFmpegSubtitlesConvertor", "format": "srt", "when": "before_dl"})
                if self.v_sub_embed.get() and mode == "video":
                    pps.append({"key": "FFmpegEmbedSubtitle", "already_have_subtitle": bool(self.v_sub_keep.get())})

        # --- trecho
        factor = 1.0
        try:
            start, end = parse_time(self.v_start.get()), parse_time(self.v_end.get())
        except ValueError:
            messagebox.showwarning("Atenção", "Tempo inválido. Use formatos como 90, 1:30 ou 01:02:03.")
            return None
        if (start is not None or end is not None) and not is_playlist:
            if end is not None and start is not None and end <= start:
                messagebox.showwarning("Atenção", "O fim do trecho deve ser maior que o início.")
                return None
            opts["download_ranges"] = yt_dlp.utils.download_range_func(
                None, [(start or 0.0, end if end is not None else float("inf"))]
            )
            opts["force_keyframes_at_cuts"] = bool(self.v_precise.get())
            notes.append(f"trecho {fmt_dur(start or 0)}–{fmt_dur(end) if end else 'fim'}")
            dur = (info or {}).get("duration")
            if dur:
                span = (min(end, dur) if end is not None else dur) - (start or 0.0)
                factor = max(span, 0) / dur

        # --- limite de velocidade
        rl_base = 0
        limit = self.v_limit.get().strip()
        if limit:
            rate = yt_dlp.utils.parse_bytes(limit)
            if not rate:
                messagebox.showwarning("Atenção", "Limite de velocidade inválido. Use, por exemplo, 500K ou 2M.")
                return None
            opts["ratelimit"] = rate
            rl_base = rate

        # --- metadados / miniatura (dependem do ffmpeg)
        if have_ff:
            if self.v_meta.get():
                pps.append({"key": "FFmpegMetadata", "add_chapters": True, "add_metadata": True})
            if self.v_thumb.get():
                opts["writethumbnail"] = True
                pps.append({"key": "EmbedThumbnail"})
        opts["postprocessors"] = pps

        est = None
        if info and not is_playlist:
            est = estimate_size(info, fmt, multi, factor)
        title = info.get("title") if info else None
        title = title or url
        if is_playlist:
            title = f"[Playlist] {title}"
        return {"url": url, "title": title, "desc": " · ".join(notes), "opts": opts, "playlist": is_playlist,
                "est": est, "compat": compat, "rl_base": rl_base}

    # ------------------------------------------------------------ fila
    def _reset_progress(self, item):
        item.update(files={}, entries={}, frac=0.0, done=0, total=item.get("est") or 0, approx=bool(item.get("est")), n_entries=0)

    def _add_item(self, item):
        with self.lock:
            self.seq += 1
            iid = str(self.seq)
            item["status"] = "Aguardando"
            self._reset_progress(item)
            row = QueueRow(
                self.qframe, item["title"], item["desc"],
                on_remove=lambda i=iid: self._remove_item(i),
                on_up=lambda i=iid: self._move_item(i, -1),
                on_down=lambda i=iid: self._move_item(i, 1),
            )
            row.pack(fill="x", pady=5, padx=2)
            if item.get("est"):
                row.set_size(f"~{fmt_size(item['est'])}")
            item["row"] = row
            self.items[iid] = item
            self.order.append(iid)
            if self.running:
                self.run_ids.add(iid)
        self._update_queue_nav()
        return iid

    def _update_queue_nav(self):
        n = len(self.order)
        self.nav["queue"].configure(text=f"Fila  ({n})" if n else "Fila")
        empty = getattr(self, "empty_q", None)
        if empty is None:
            return
        # decide pela situação do convite (frame comum); a lista é um CTkScrollableFrame,
        # cujo pack() é redirecionado para um frame interno e não responde a winfo_manager()
        if n:
            if empty.winfo_manager():
                empty.pack_forget()
                self.qframe.pack(fill="both", expand=True)
        elif not empty.winfo_manager():
            self.qframe.pack_forget()
            empty.pack(fill="x", pady=(6, 0))

    def _add_clicked(self):
        url = self._url()
        if not url:
            messagebox.showwarning("Atenção", "Cole um link primeiro.")
            return None
        item = self._build_item(url)
        if item:
            self._save_cfg()
            iid = self._add_item(item)
            self.v_status.set("Item adicionado à fila.")
            return iid
        return None

    def _download_now(self):
        if self._add_clicked():
            self._show("queue")
            self._start_queue()

    def _drop_item_locked(self, iid):
        """Tira o item da fila (o chamador segura self.lock). Devolve o item removido."""
        item = self.items.pop(iid, None)
        if iid in self.order:
            self.order.remove(iid)
        self.run_ids.discard(iid)
        self.skip.discard(iid)
        return item

    def _remove_item(self, iid):
        with self.lock:
            item = self.items.get(iid)
            if not item:
                return
            if item["status"] == "Baixando":
                # baixando: pede para o worker interromper; o cartão sai quando ele parar
                self.skip.add(iid)
                item["live"] = "Cancelando…"
                row = item.get("row")
                if row is not None:
                    try:
                        row.set_state("Cancelando…", MUTED)
                    except Exception:  # noqa: BLE001
                        pass
                return
            self._drop_item_locked(iid)
        item["row"].destroy()
        self._update_queue_nav()

    def _clear_done(self):
        for iid in [i for i in self.order if self.items[i]["status"] in ("Concluído", "Concluído com avisos")]:
            self._remove_item(iid)

    def _start_queue(self):
        if self._workers_alive():
            return
        with self.lock:
            for iid in self.order:
                if self.items[iid]["status"] in ("Erro", "Cancelado"):
                    self.items[iid]["status"] = "Aguardando"
                    self._reset_progress(self.items[iid])
                    self._row_reset(iid)
            waiting = [i for i in self.order if self.items[i]["status"] == "Aguardando"]
            if not waiting:
                self.v_status.set("A fila está vazia — adicione um link.")
                return
            self.run_ids = set(waiting)
        n = max(1, min(self._parallel_value(), len(waiting)))
        self.run_parallel = n
        self.cancel.clear()
        self.skip.clear()
        self.stopped = 0
        self.run_ok = self.run_failed = 0
        self.run_active = n
        self._cancel_power_off(quiet=True)  # começou outra fila: não desligue o PC no meio dela
        self.running = True
        self._set_total_active(True)
        self.cur_speed = 0
        self.last_summary = None
        self.btn_start.configure(state="disabled")
        self.btn_cancel.configure(state="normal", text="Cancelar")
        self.stat_text["pct_val"] = 0.0
        self.bar_total.set(0)
        self.lbl_pct.configure(text="0%")
        self.v_status.set("Baixando…" if n == 1 else f"Baixando {n} ao mesmo tempo…")
        self.workers = [threading.Thread(target=self._worker, daemon=True) for _ in range(n)]
        self.worker = self.workers[0]  # compatibilidade: o programa antigo só tinha um
        for t in self.workers:
            t.start()

    def _row_reset(self, iid):
        row = self.items[iid]["row"]
        row.set_state("Aguardando")
        row.set_progress(0)
        row.set_desc(short(self.items[iid]["desc"], 80), MUTED)
        est = self.items[iid].get("est")
        row.set_size(f"~{fmt_size(est)}" if est else "")

    def _cancel(self):
        if self.cancel.is_set():
            return
        self.cancel.set()
        self.v_status.set("Cancelando…")
        self.btn_cancel.configure(state="disabled", text="Cancelando…")
        for iid in list(self.order):  # o cartão do item atual mostra na hora que parou de baixar
            it = self.items.get(iid)
            if it and it["status"] == "Baixando":
                it["live"] = "Cancelando…"
                try:
                    it["row"].set_state("Cancelando…", MUTED)
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------ download (thread)
    def _download(self, item, opts, stop=None, progress=None):
        """Baixa um item. Se o Facebook recusar o acesso, tenta de novo se passando por
        navegador (é o que costuma resolver lá; veja o issue 17906 do yt-dlp)."""
        target = impersonate_target()
        primeira = True
        while True:
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    if item.get("compat"):
                        ydl.add_post_processor(
                            CompatMP4PP(ydl, should_stop=stop or self.cancel.is_set, on_progress=progress),
                            when="after_move",
                        )
                    return ydl.download([item["url"]])
            except Cancelado:
                raise
            except Exception as exc:  # noqa: BLE001
                if self.cancel.is_set():
                    raise Cancelado() from exc
                if not primeira or not target or not needs_impersonate_retry(item["url"], exc):
                    raise
                primeira = False
                self.q.put(("log", f"Falhou: {clean_error(exc)}"))
                self.q.put(("log", f"O Facebook recusou o acesso; tentando de novo como navegador ({target})..."))
                opts = dict(opts, impersonate=target)
                self._reset_progress(item)

    def _run_items(self):
        """Baixa os itens 'Aguardando' até acabarem (ou cancelarem). Devolve (ok, falhas)."""
        ok = failed = 0
        while not self.cancel.is_set():
            with self.lock:
                iid = next((i for i in self.order if self.items[i]["status"] == "Aguardando"), None)
                if iid is None:
                    break
                self.items[iid]["status"] = "Baixando"
            item = self.items[iid]
            self.q.put(("state", iid, "Baixando", None))
            opts = dict(item["opts"])
            base = item.get("rl_base") or 0
            if base:  # o limite vale para a soma dos downloads simultâneos, não para cada um
                opts["ratelimit"] = split_ratelimit(base, self.run_parallel)
            opts["logger"] = QLogger(self.q)
            opts["progress_hooks"] = [self._make_hook(iid)]
            opts["postprocessor_hooks"] = [self._make_pp_hook(iid)]
            self.q.put(("log", f"\n=== {item['title']}"))
            error = ""
            try:
                code = self._download(
                    item, opts, stop=lambda: self._stop_requested(iid),
                    progress=lambda pct, i=iid: self.q.put(("pppct", i, pct)),
                )
                if self._stop_requested(iid):  # cancelaram durante a junção/conversão: não é "concluído"
                    raise Cancelado()
                if code:
                    item["status"] = "Concluído com avisos" if item.get("playlist") else "Erro"
                    error = "O yt-dlp terminou com erro. Veja o Registro para os detalhes."
                else:
                    item["status"] = "Concluído"
                if item["status"] == "Erro":
                    failed += 1
                else:
                    ok += 1
            except Cancelado:
                item["status"] = "Cancelado"
            except Exception as exc:  # noqa: BLE001
                if self.cancel.is_set():
                    item["status"] = "Cancelado"
                else:
                    item["status"] = "Erro"
                    failed += 1
                    raw = clean_error(exc)
                    error = friendly_error(raw)
                    self.q.put(("log", f"Falhou: {raw}"))
                    if cookie_error(raw):
                        self.q.put(("log", COOKIE_HELP))
            self.q.put(("state", iid, item["status"], error))
        return ok, failed

    def _worker(self):
        """Um dos threads da fila: roda os itens e avisa o fim só quando o último terminar."""
        ok = failed = 0
        try:
            ok, failed = self._run_items()
        except Exception as exc:  # noqa: BLE001 - um erro inesperado não pode deixar a fila presa
            self.q.put(("log", f"(erro interno na fila: {exc})"))
        finally:
            with self.lock:
                self.run_ok += ok
                self.run_failed += failed
                self.run_active -= 1
                ultimo = self.run_active <= 0
            if ultimo:
                self.q.put(("fim", self.run_ok, self.run_failed))

    def _stop_requested(self, iid):
        return self.cancel.is_set() or iid in self.skip

    def _make_hook(self, iid):
        def hook(d):
            if self._stop_requested(iid):
                raise Cancelado()
            status = d.get("status")
            info = d.get("info_dict") or {}
            key = d.get("filename") or d.get("tmpfilename") or info.get("id") or "?"
            done = d.get("downloaded_bytes") or 0
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if status == "finished":
                total = d.get("total_bytes") or done
                done = total
            self.q.put((
                "dl", iid,
                {
                    "key": key, "done": done, "total": total, "finished": status == "finished",
                    "estimated": not d.get("total_bytes") and bool(d.get("total_bytes_estimate")),
                    "speed": d.get("speed") or 0, "eta": d.get("eta"),
                    "idx": info.get("playlist_index"), "n": info.get("n_entries") or info.get("playlist_count"),
                    "title": info.get("title"),
                },
            ))

        return hook

    def _make_pp_hook(self, iid):
        def hook(d):
            # confere em qualquer etapa: cancelar durante a junção/conversão não pode terminar em "Concluído"
            if self._stop_requested(iid):
                raise Cancelado()
            if d.get("status") == "started":
                self.q.put(("pp", iid, str(d.get("postprocessor"))))

        return hook

    # ------------------------------------------------------------ modelo de progresso (thread da interface)
    def _on_dl(self, iid, d):
        it = self.items.get(iid)
        if not it:
            return
        it["speed"] = 0 if d["finished"] else (d["speed"] or 0)  # cada item guarda a sua; o painel soma
        idx, n = d.get("idx"), d.get("n")
        if it["playlist"] and idx and n:
            it["n_entries"] = n
            ent = it["entries"].setdefault(idx, {})
            ent[d["key"]] = (d["done"], d["total"])
            files = [v for e in it["entries"].values() for v in e.values()]
        else:
            it["files"][d["key"]] = (d["done"], d["total"])
            files = list(it["files"].values())
        done = sum(v[0] for v in files)
        known = sum(max(v[1], v[0]) for v in files)

        if it["playlist"] and idx and n:
            ent = it["entries"][idx]
            e_done = sum(v[0] for v in ent.values())
            e_tot = sum(max(v[1], v[0]) for v in ent.values())
            e_frac = e_done / e_tot if e_tot else 0
            frac = ((idx - 1) + min(e_frac, 1.0)) / n
            total = known / max(len(it["entries"]), 1) * n
            approx = True
        else:
            denom = max(known, it.get("est") or 0)
            frac = done / denom if denom else 0
            total = denom
            approx = denom > known or d["estimated"]

        it["frac"] = max(it["frac"], min(frac, 0.99))
        it["done"] = done
        it["total"] = max(total, done)
        it["approx"] = approx
        parts = [f"{it['frac'] * 100:.0f}%"]
        if d["speed"]:
            parts.append(f"{fmt_size(d['speed'])}/s")
        if d["eta"] is not None:
            parts.append(f"falta {fmt_dur(d['eta'])}")
        it["live"] = "  ·  ".join(parts)
        if d.get("title") and it["title"] == it["url"]:
            it["title"] = d["title"]
            it["row"].set_title(d["title"])

    def _refresh_row(self, iid):
        """Leva para o cartão da fila o que está no modelo do item."""
        it = self.items.get(iid)
        if not it:
            return
        row = it["row"]
        row.set_progress(it["frac"])
        if it["total"]:
            row.set_size(f"{fmt_size(it['done'])} / {'~' if it['approx'] else ''}{fmt_size(it['total'])}")
        elif it["done"]:
            row.set_size(fmt_size(it["done"]))
        status = it["status"]
        if status == "Baixando" and self._stop_requested(iid):
            row.set_state("Cancelando…", MUTED)
        elif status == "Baixando" and it.get("pp"):
            segs = int(time.time() - it.get("pp_started", time.time()))
            if it.get("pp_pct") is not None:
                row.set_state(f"Convertendo… {it['pp_pct'] * 100:.0f}%", ACCENT)
            else:
                row.set_state(f"Processando ({short(it.get('pp') or '', 18)}) {fmt_dur(segs)}", ACCENT)
        elif status == "Baixando":
            row.set_state(it.get("live") or "Baixando…", ACCENT)
        elif status in ("Concluído", "Concluído com avisos"):
            row.set_state(status, DONE)
        elif status == "Erro":
            row.set_state("Erro", RED)
            row.set_error(it.get("error") or "Falhou. Veja o Registro.")
        elif status == "Cancelado":
            row.set_state("Cancelado")
        else:
            row.set_state("Aguardando")
        row.btn_x.configure(state="normal")  # o X também interrompe um item que está baixando
        movable = "normal" if status == "Aguardando" else "disabled"
        row.btn_up.configure(state=movable)
        row.btn_down.configure(state=movable)

    def _on_state(self, iid, status, extra):
        it = self.items.get(iid)
        if not it:
            return
        if status == "Cancelado" and iid in self.skip:
            # o usuário tirou este item pelo X enquanto baixava: agora que parou, o cartão sai
            with self.lock:
                gone = self._drop_item_locked(iid)
            self.stopped += 1
            if gone and gone.get("row") is not None:
                gone["row"].destroy()
            self._update_queue_nav()
            return
        it["status"] = status
        if status in ("Concluído", "Concluído com avisos"):
            it["frac"] = 1.0
            it["total"] = max(it["total"], it["done"])
            it["approx"] = False
        elif status == "Erro":
            it["error"] = extra or "Falhou. Veja o Registro."
        if status in ("Concluído", "Concluído com avisos", "Erro"):
            self._record_history(it, status)
        self.dirty_rows.add(iid)

    def _stat(self, key, text):
        """Só mexe no rótulo quando o texto muda de verdade."""
        if self.stat_text.get(key) != text:
            self.stat_text[key] = text
            self.stat[key].configure(text=text)

    def _refresh_total(self):
        ids = [i for i in self.run_ids if i in self.items]
        n = len(ids)
        if not n:
            return
        frac_sum = done_b = total_b = 0
        finished = 0
        unknown = False
        for iid in ids:
            it = self.items[iid]
            if it["status"] in FINAL_STATES:
                finished += 1
                frac_sum += 1.0 if it["status"] in ("Concluído", "Concluído com avisos") else it["frac"]
            else:
                frac_sum += it["frac"]
            done_b += it["done"]
            t = it["total"] or it.get("est") or 0
            total_b += t
            if not t or it["approx"]:
                unknown = unknown or not t
        pct = frac_sum / n
        if abs(pct - self.stat_text.get("pct_val", -1.0)) >= 0.001:
            self.stat_text["pct_val"] = pct
            self.bar_total.set(min(pct, 1.0))
            self.lbl_pct.configure(text=f"{pct * 100:.0f}%")
        self._stat("items", f"{finished} de {n}")
        if total_b and not unknown:
            self._stat("bytes", f"{fmt_size(done_b)} / ~{fmt_size(max(total_b, done_b))}")
        else:
            self._stat("bytes", f"{fmt_size(done_b)} baixados")
        # com vários downloads ao mesmo tempo, a velocidade do painel é a soma deles
        speed = sum(self.items[i].get("speed", 0) for i in ids if self.items[i]["status"] == "Baixando")
        self.cur_speed = speed
        if self.running and speed:
            self._stat("speed", f"{fmt_size(speed)}/s")
            if total_b and not unknown and total_b > done_b:
                self._stat("eta", fmt_dur((total_b - done_b) / speed))
            else:
                self._stat("eta", "calculando…")
        elif not self.running:
            self._stat("speed", "—")
            self._stat("eta", "—")

    # ------------------------------------------------------------ fila de mensagens (threads -> interface)
    def _ui_error(self, exc):
        """Erro inesperado na interface: registra e nunca deixa a análise presa em “Analisando…”."""
        self._log(f"(erro interno na interface: {exc})")
        where = traceback.extract_tb(exc.__traceback__)
        if where:
            last = where[-1]
            self._log(f"  em {os.path.basename(last.filename)}:{last.lineno} ({last.name})")
        if self.analyzing:
            self._analyze_recover(exc)

    def _pump(self):
        if self.tray_open_requested:
            self.tray_open_requested = False
            self._tray_open()
        if self.tray_quit_requested:
            self.tray_quit_requested = False
            self._on_close()
        agora = time.time()
        if agora - getattr(self, "pp_tick", 0.0) >= 1.0:  # "Processando 01:23" anda com o relógio
            self.pp_tick = agora
            for iid, it in list(self.items.items()):
                if it.get("pp") and it["status"] == "Baixando":
                    self.dirty_rows.add(iid)
        dirty = False
        rows = set()
        try:
            while True:
                msg = self.q.get_nowait()
                try:
                    kind = msg[0]
                    if kind == "log":
                        self._log(msg[1])
                    elif kind == "dl":
                        self._on_dl(msg[1], msg[2])
                        rows.add(msg[1])
                        dirty = True
                    elif kind == "pp":
                        it = self.items.get(msg[1])
                        if it:
                            it["pp"] = msg[2]
                            it["pp_started"] = time.time()
                            it["pp_pct"] = None
                            rows.add(msg[1])
                            dirty = True
                    elif kind == "pppct":
                        it = self.items.get(msg[1])
                        if it:
                            it["pp_pct"] = msg[2]
                            rows.add(msg[1])
                            dirty = True
                    elif kind == "state":
                        self._on_state(msg[1], msg[2], msg[3])
                        rows.add(msg[1])
                        dirty = True
                    elif kind == "info":
                        self._on_info(msg[1], msg[2], msg[3] if len(msg) > 3 else None)
                    elif kind == "cookietest":
                        self._on_cookie_test(msg)
                    elif kind == "info_error":
                        if len(msg) > 3 and msg[3] != self.analyze_try:
                            continue  # erro de uma análise antiga: a atual ainda está valendo
                        self.analyzing = False
                        self.btn_analyze.configure(state="normal", text="Analisar")
                        self.lbl_title.configure(text="Falha ao analisar o link.")
                        self.lbl_meta.configure(text=short(msg[2], 160))
                        self._log("Erro ao analisar: " + msg[2])
                        if cookie_error(msg[2]):
                            self._log(COOKIE_HELP)
                            if messagebox.askyesno(
                                "Cookies do navegador",
                                friendly_error(msg[2]) + "\n\n" + COOKIE_HELP
                                + "\n\nAbrir as Configurações para escolher o arquivo cookies.txt agora?",
                            ):
                                self._show("settings")
                            continue
                        hint = ""
                        if "youtu" in msg[1] and not detect_js_runtime():
                            hint = "\n\nDica: o YouTube exige um runtime JavaScript (Deno). Abra Ferramentas e instale."
                        messagebox.showerror(
                            "Não foi possível analisar",
                            friendly_error(msg[2]) + hint + "\n\nDetalhe técnico:\n" + clean_error(msg[2])[:300],
                        )
                    elif kind == "thumb":
                        if self.info and self.info.get("thumbnail") == msg[1]:
                            self._set_thumb(msg[2])
                    elif kind == "fim":
                        self._on_fim(msg[1], msg[2])
                        dirty = True
                    elif kind == "tool":
                        self._on_tool_msg(msg)
                    elif kind == "update":
                        self._on_update_result(msg[1], msg[2], msg[3])
                    elif kind == "upd":
                        self._on_upd_msg(msg)
                    elif kind == "ytdlp":
                        self._on_ytdlp_msg(msg)
                    elif kind == "search":
                        self._search_done(msg[1], msg[2], msg[3])
                    elif kind == "status":
                        self.v_status.set(msg[1])
                except Exception as exc:  # noqa: BLE001
                    self._ui_error(exc)
        except queue.Empty:
            pass
        except Exception as exc:  # noqa: BLE001
            self._ui_error(exc)
        finally:
            try:
                self.dirty_rows |= rows
                if dirty:
                    self.dirty_total = True
                self._flush_ui()
            except Exception as exc:  # noqa: BLE001
                self._ui_error(exc)
            try:
                self.after(80, self._pump)
            except tk.TclError:  # janela já fechada
                pass

    def _flush_ui(self):
        """Aplica na tela o que mudou. Com a janela minimizada nada é desenhado: os pedidos
        ficam guardados e saem de uma vez quando ela volta (redesenhar escondido atrasava a volta)."""
        if self.state() == "iconic":
            return
        rows, self.dirty_rows = self.dirty_rows, set()
        for iid in rows:
            self._refresh_row(iid)
        if self.dirty_total or self.running:
            self._refresh_total()
        self.dirty_total = False
        if self.current_page == "history" and self.hist_dirty:
            self._render_history()  # ficou pendente enquanto a janela estava minimizada

    def _on_fim(self, ok, failed):
        self.running = False
        self._set_total_active(False)
        self.btn_start.configure(state="normal")
        self.btn_cancel.configure(state="disabled", text="Cancelar")
        self.dirty_total = True
        self._flush_ui()
        done_b = sum(self.items[i]["done"] for i in self.run_ids if i in self.items)
        if self.cancel.is_set():
            self.v_status.set("Cancelado.")
        elif self.stopped and not (ok or failed):
            self.v_status.set(f"Cancelado: {self.stopped} item(ns) interrompido(s).")
        else:
            extra = f", {self.stopped} interrompido(s)" if self.stopped else ""
            self.v_status.set(f"Concluído: {ok} com sucesso, {failed} com erro{extra}  ·  {fmt_size(done_b)} baixados")
            if ok or failed:
                if self.v_sound.get() and not play_finish_sound():
                    self.bell()  # nos sistemas sem som do sistema, o bell do Tk
                if self.v_notify.get() and self._should_notify():
                    self._toast(
                        "Downloads terminados" if not failed else "Downloads terminaram com erros",
                        f"{ok} com sucesso, {failed} com erro  ·  {fmt_size(done_b)} baixados",
                    )
        kind = POWER_ACTIONS.get(self.v_onfinish.get())
        if kind and ok and not self.cancel.is_set():
            self._arm_power_off(kind)
        self._stat("speed", "—")
        self._stat("eta", "—")

    # ------------------------------------------------------------ atualização do próprio programa
    def _startup_update_check(self):
        if self.v_autoupdate.get() and UPDATE_REPO:
            self._check_update(manual=False)

    def _on_update_click(self):
        if self.update_info:
            self._ask_update()
        else:
            self._check_update(manual=True)

    def _check_update(self, manual):
        if not REPO_RE.match(UPDATE_REPO or ""):
            if manual:
                messagebox.showinfo(
                    "Atualização",
                    "Esta cópia do programa não está ligada a um repositório do GitHub, então não consegue "
                    "verificar atualizações sozinha.\n\nBaixe a versão mais recente na página Releases do projeto.",
                )
            return
        self.btn_update.configure(state="disabled", text="Verificando…")
        threading.Thread(target=self._update_worker, args=(manual,), daemon=True).start()

    def _update_worker(self, manual):
        try:
            self.q.put(("update", fetch_latest_release(UPDATE_REPO), manual, None))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("update", None, manual, str(exc)))

    def _set_update_button(self, info):
        if info:
            self.btn_update.configure(
                state="normal", text=f"Atualizar para v{info['version']}",
                fg_color=ACCENT, hover_color=ACCENT_H, text_color="white",
            )
        else:
            self.btn_update.configure(
                state="normal", text="Verificar atualização", fg_color=SOFT, hover_color=SOFT_H, text_color=TXT,
            )

    def _on_update_result(self, info, manual, error):
        if error or not info:
            self.update_info = None
            self._set_update_button(None)
            if manual:
                messagebox.showerror(
                    "Atualização",
                    "Não foi possível verificar agora (sem internet ou limite do GitHub). Tente mais tarde.\n\n"
                    + short(error or "", 200),
                )
            return
        if is_newer(info["version"], APP_VERSION):
            self.update_info = info
            self._set_update_button(info)
            self.v_status.set(f"Nova versão disponível: v{info['version']}")
            if manual:
                self._ask_update()
        else:
            self.update_info = None
            self._set_update_button(None)
            if manual:
                messagebox.showinfo("Atualização", f"Você já está na versão mais recente (v{APP_VERSION}).")

    def _ask_update(self):
        info = self.update_info
        if not info:
            return
        if self._workers_alive():
            messagebox.showwarning("Atualização", "Há downloads em andamento. Termine ou cancele antes de atualizar.")
            return
        notes = short(info["notes"], 500) if info["notes"] else "(sem notas)"
        head = f"Versão instalada: v{APP_VERSION}\nNova versão: v{info['version']}\n\nNovidades:\n{notes}\n\n"
        mode = pick_update_mode(info)
        if mode == "patch":
            size = f" (~{fmt_size(info['patch_size'])})" if info.get("patch_size") else ""
            if messagebox.askyesno(
                f"Nova versão v{info['version']}",
                head + f"Baixar só o que mudou{size} e atualizar agora? O programa fecha e abre de novo sozinho.",
            ):
                self._do_update(info)
        elif mode == "installer":
            if messagebox.askyesno(
                f"Nova versão v{info['version']}",
                head + "Baixar e instalar agora? O programa fecha e abre de novo sozinho.",
            ):
                self._do_update(info)
        elif messagebox.askyesno(f"Nova versão v{info['version']}", head + "Abrir a página de download no navegador?"):
            webbrowser.open(info["page"])

    def _do_update(self, info):
        win = self.upd_win = ctk.CTkToplevel(self, fg_color=BG)
        win.title("Atualizando…")
        win.geometry("460x150")
        win.transient(self)
        win.protocol("WM_DELETE_WINDOW", lambda: None)  # não fechar durante o download
        lbl(win, f"Baixando a versão v{info['version']}…", bold=True).pack(anchor="w", padx=20, pady=(20, 8))
        self.upd_bar = ctk.CTkProgressBar(win, height=10, corner_radius=5, progress_color=ACCENT, fg_color=FIELD)
        self.upd_bar.set(0)
        self.upd_bar.pack(fill="x", padx=20)
        self.upd_msg = lbl(win, "", muted=True, size=12)
        self.upd_msg.pack(anchor="w", padx=20, pady=8)
        threading.Thread(target=self._update_download_worker, args=(info,), daemon=True).start()

    def _update_download_worker(self, info):
        try:
            folder = os.path.join(tempfile.gettempdir(), "vibegrap-update")
            os.makedirs(folder, exist_ok=True)
            if pick_update_mode(info) == "patch":
                try:  # atualização leve; se qualquer etapa falhar, cai no instalador completo
                    zp = os.path.join(folder, "VibeGrap-App.zip")
                    download_patch(info, zp, lambda pct: self.q.put(("upd", "pct", pct)))
                    stage = extract_patch(zp, os.path.join(folder, "patch"))
                    exe = apply_patch(stage, exe_dir(), os.path.basename(sys.executable))
                    self.q.put(("upd", "done", exe, None, "patch"))
                    return
                except Exception as exc:  # noqa: BLE001
                    if not info.get("asset_url"):
                        raise
                    self.q.put(("upd", "txt", "A atualização leve não deu certo. Baixando o instalador completo…"))
            dest = os.path.join(folder, "VibeGrap-Setup.exe")
            download_update(info, dest, lambda pct: self.q.put(("upd", "pct", pct)))
            self.q.put(("upd", "done", dest, None))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("upd", "done", None, str(exc)))

    def _on_upd_msg(self, msg):
        if msg[1] == "txt":
            if self.upd_win is not None and self.upd_win.winfo_exists():
                self.upd_msg.configure(text=msg[2])
            return
        if msg[1] == "pct":
            if self.upd_win is not None and self.upd_win.winfo_exists():
                self.upd_bar.set(msg[2] / 100)
                self.upd_msg.configure(text=f"{msg[2]:.0f}%")
            return
        path, error = msg[2], msg[3]
        if error or not path:
            if self.upd_win is not None and self.upd_win.winfo_exists():
                self.upd_win.destroy()
            if messagebox.askyesno(
                "Atualização",
                "Não foi possível baixar a atualização:\n" + short(error or "", 200) + "\n\nAbrir a página de download no navegador?",
            ) and self.update_info:
                webbrowser.open(self.update_info["page"])
            return
        if len(msg) > 4 and msg[4] == "patch":
            self.upd_msg.configure(text="Pronto! Reiniciando o programa…")
            relaunch_app(path, exe_dir())
            self.after(500, self._quit_for_update)
            return
        self.upd_msg.configure(text="Abrindo o instalador… o programa vai fechar e abrir de novo.")
        self._launch_installer(path)
        self.after(500, self._quit_for_update)

    def _launch_installer(self, path):
        cmd = [path] + INSTALLER_ARGS
        flags = (0x00000008 | 0x00000200) if IS_WIN else 0  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(cmd, creationflags=flags, close_fds=True)
        return cmd

    def _quit_for_update(self):
        self._save_cfg()
        self.destroy()
        os._exit(0)

    # ------------------------------------------------------------ vários links
    def _batch_dialog(self):
        win = ctk.CTkToplevel(self, fg_color=BG)
        win.title("Adicionar vários links")
        win.geometry("640x420")
        win.transient(self)
        lbl(win, "Um link por linha (usam as opções atuais da tela):", bold=True).pack(anchor="w", padx=18, pady=(18, 6))
        txt = ctk.CTkTextbox(win, corner_radius=10, fg_color=CARD, border_width=1, border_color=BORDER, text_color=TXT)
        txt.pack(fill="both", expand=True, padx=18)
        try:
            clip = self.clipboard_get()
            if "http" in clip:
                txt.insert("1.0", clip.strip() + "\n")
        except tk.TclError:
            pass

        def add():
            urls = [u.strip() for u in txt.get("1.0", "end").splitlines() if u.strip()]
            n = 0
            for u in urls:
                item = self._build_item(u)
                if item:
                    self._add_item(item)
                    n += 1
            self._save_cfg()
            self.v_status.set(f"{n} link(s) adicionados à fila.")
            win.destroy()
            if n:
                self._show("queue")

        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=14)
        btn(row, "Adicionar à fila", add, "primary", width=160).pack(side="left")
        btn(row, "Fechar", win.destroy, "soft", width=100).pack(side="left", padx=8)
        win.after(150, win.focus)

    # ------------------------------------------------------------ ferramentas
    def _refresh_tools(self):
        ff, fp, js = find_tool("ffmpeg"), find_tool("ffprobe"), detect_js_runtime()
        upd = "cópia atualizada ativa" if UPDATE_ZIPAPP in sys.path else "versão embutida"
        self.v_tools.set(
            f"yt-dlp      {YTDLP_VERSION}   ({upd})\n"
            f"ffmpeg      {ff or 'NÃO ENCONTRADO'}\n"
            f"ffprobe     {fp or 'NÃO ENCONTRADO'}\n"
            f"JavaScript  {js[0] + '  (' + js[1] + ')' if js else 'NÃO ENCONTRADO (Deno/Node/Bun)'}"
        )

    def _run_tool(self, which):
        if which in ("ffmpeg", "deno") and not IS_WIN:
            messagebox.showinfo(
                "Instalação manual",
                "Neste sistema, instale pelo gerenciador de pacotes (ex.: sudo apt install ffmpeg; Deno: https://deno.com).",
            )
            return
        for b in self.tool_buttons:
            b.configure(state="disabled")
        self.pb_tools.set(0)
        self.v_tools_msg.set("Baixando…")
        threading.Thread(target=self._tool_worker, args=(which,), daemon=True).start()

    def _tool_worker(self, which):
        def progress(pct):
            self.q.put(("tool", "pct", pct))

        try:
            tmp = os.path.join(DATA_DIR, "download.tmp")
            if which == "ffmpeg":
                last = None
                for url in FFMPEG_URLS:
                    try:
                        download_file(url, tmp, progress)
                        last = None
                        break
                    except Exception as exc:  # noqa: BLE001
                        last = exc
                if last:
                    raise last
                self.q.put(("tool", "msg", "Extraindo ffmpeg…"))
                names = extract_from_zip(tmp, {"ffmpeg.exe", "ffprobe.exe"}, require_bin_dir=True)
                if "ffmpeg.exe" not in names:
                    raise RuntimeError("ffmpeg.exe não encontrado no arquivo baixado.")
            elif which == "deno":
                download_file(DENO_URL, tmp, progress)
                names = extract_from_zip(tmp, {"deno.exe"})
                if not names:
                    raise RuntimeError("deno.exe não encontrado no arquivo baixado.")
            else:
                stage_ytdlp_update(progress)
            if os.path.exists(tmp):
                os.remove(tmp)
            self.q.put(("tool", "done", "Concluído!" + (" Reinicie o programa para usar a nova versão do yt-dlp." if which == "ytdlp" else "")))
        except Exception as exc:  # noqa: BLE001
            self.q.put(("tool", "done", f"Falhou: {exc}"))

    def _on_tool_msg(self, msg):
        if msg[1] == "pct":
            self.pb_tools.set(msg[2] / 100)
        elif msg[1] == "msg":
            self.v_tools_msg.set(msg[2])
        elif msg[1] == "done":
            self.v_tools_msg.set(msg[2])
            self.pb_tools.set(1)
            for b in self.tool_buttons:
                b.configure(state="normal")
            self._refresh_tools()


if __name__ == "__main__":
    App().mainloop()
