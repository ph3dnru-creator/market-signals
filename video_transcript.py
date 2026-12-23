"""Fetch full captions; if unavailable, transcribe downloaded audio with OpenAI."""
import os
import math
import re
import sys
import time
import subprocess
import tempfile
from pathlib import Path

from video_analysis import AnalysisError


class QuietLogger:
    def debug(self, message):
        pass
    def warning(self, message):
        pass
    def error(self, message):
        pass


def fetch_transcript(video_id, duration=0):
    if not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
        raise AnalysisError("Invalid video ID")
    import requests
    for provider in ("youtube", "freetranscriptapi", "transcribeyoutube"):
        try:
            if provider == "youtube":
                rows = [{"text": x.text, "start": x.start, "duration": x.duration}
                        for x in direct_captions(video_id)]
                lang = 'ru'
            else:
                # Send only the public video identifier. Never forward cookies or plan data.
                if provider == "freetranscriptapi":
                    response = requests.get("https://api.freetranscriptapi.com/v1/transcript",
                        params={"video_url": video_id, "lang": "ru"}, timeout=(5, 35), allow_redirects=False)
                else:
                    # At most six jobs per daily run, five requests/minute on this endpoint.
                    time.sleep(13)
                    response = requests.post("https://transcribeyoutube.com/api/transcript",
                        json={"url": "https://youtu.be/" + video_id, "lang": "ru"}, timeout=(5, 35), allow_redirects=False)
                if response.status_code != 200 or len(response.content) > 3000000:
                    raise AnalysisError("Caption service unavailable")
                data = response.json()
                if data.get("videoId", video_id) != video_id or data.get("ok") is False:
                    raise AnalysisError("Caption mismatch")
                rows = data["transcript"]
                lang = data.get("selectedLang", data.get("language", ""))
            if not lang.startswith(("ru", "en")):
                raise AnalysisError("Unexpected language")
            lines, end, last = [], 0, -1
            for row in rows:
                start = float(row["start"])
                length = float(row.get("duration", row.get("dur", 0)))
                text = row["text"].strip()
                if not math.isfinite(start + length) or length < 0 or start < 0 or start < last - 1:
                    raise AnalysisError("Invalid caption times")
                if text:
                    if not lines and start > 90:
                        raise AnalysisError("Caption start missing")
                    lines.append(f"[{start:.1f}] {text}")
                    end, last = max(end, start + length), start
            text = "\n".join(lines)
            if not 400 <= len(text) <= 300000 or end < 30 or (duration and not duration*.90 <= end <= duration*1.1 + 10):
                raise AnalysisError("Incomplete captions")
            print("Captions OK", video_id, provider, len(text), round(end), duration, flush=True)
            return dict(complete=True, transcript=text, source=provider, language=lang, duration=duration)
        except Exception as error:
            print("Captions unavailable", video_id, provider, type(error).__name__, file=sys.stderr)
    return transcribe_audio(video_id)


def direct_captions(video_id):
    from youtube_transcript_api import YouTubeTranscriptApi
    import requests
    class TimedSession(requests.Session):
        def request(self, *args, **kwargs):
            kwargs.setdefault('timeout', 30)
            return super().request(*args, **kwargs)
    return YouTubeTranscriptApi(http_client=TimedSession()).fetch(video_id, languages=['ru'])



def transcribe_audio(video_id):
    import yt_dlp
    import requests
    key = os.environ.get('OPENAI_API_KEY', '')
    if not key:
        raise AnalysisError('OPENAI_API_KEY is not configured')
    with tempfile.TemporaryDirectory(prefix='capital-audio-') as directory:
        options = {'format': 'bestaudio/best', 'outtmpl': directory + '/audio.%(ext)s',
                   'noplaylist': True, 'quiet': True, 'logger': QuietLogger(),
                   'socket_timeout': 30, 'retries': 1, 'extractor_retries': 1,
                   'match_filter': lambda info, incomplete: 'Video exceeds 3 hours' if info.get('duration', 0) > 10800 else None,
                   'max_filesize': 250 * 1024 * 1024}
        try:
            with yt_dlp.YoutubeDL(options) as downloader:
                info = downloader.extract_info('https://www.youtube.com/watch?v=' + video_id, download=True)
                media = Path(downloader.prepare_filename(info))
            if not media.is_file():
                raise AnalysisError('Audio download unavailable')
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(media),
                            '-vn', '-ac', '1', '-ar', '16000', '-b:a', '48k',
                            '-f', 'segment', '-segment_time', '600', directory + '/part%03d.mp3'],
                           check=True, timeout=300, capture_output=True)
        except Exception:
            raise AnalysisError('YouTube captions and audio unavailable') from None
        texts = []
        chunks = sorted(Path(directory).glob('part*.mp3'))
        if not chunks:
            raise AnalysisError('No audio chunks')
        for index, chunk in enumerate(chunks):
            if chunk.stat().st_size > 24 * 1024 * 1024:
                raise AnalysisError('Audio chunk exceeds API limit')
            try:
                with chunk.open('rb') as audio:
                    response = requests.post('https://api.openai.com/v1/audio/transcriptions',
                        headers={'Authorization': 'Bearer ' + key},
                        files={'file': (chunk.name, audio, 'audio/mpeg')},
                        data={'model': 'gpt-4o-mini-transcribe', 'language': 'ru'}, timeout=300)
                if response.status_code != 200:
                    raise AnalysisError(f'Transcription API HTTP {response.status_code}')
                text = response.json().get('text', '')
                if not text.strip():
                    raise AnalysisError('Empty audio transcription')
                texts.append(f'[Фрагмент с {index * 10}:00]\n{text}')
            except AnalysisError:
                raise
            except Exception:
                raise AnalysisError('Audio transcription request failed') from None
        text = '\n'.join(texts)
        if len(text) < 400:
            raise AnalysisError('Transcript is too short to analyze')
        return {'complete': True, 'transcript': text, 'source': 'openai_audio',
                'title': info.get('title'), 'duration': info.get('duration')}
