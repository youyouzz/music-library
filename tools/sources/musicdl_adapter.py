"""只在显式运行自检时联网，不接收私人歌单或任意下载地址。"""
import json
import subprocess
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit


def check_musicdl(logs: Path):
    from musicdl.modules.sources.wikimediacommons import WikimediaCommonsMusicClient

    logs.mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(dir=logs) as folder:
        client = WikimediaCommonsMusicClient(work_dir=folder, search_size_per_source=1,
                                             disable_print=True, max_retries=1)
        for headers in (client.default_search_headers, client.default_download_headers):
            headers['user-agent'] = 'MusicLibraryCheck/1.0 (local test; https://github.com/CharlesPikachu/musicdl)'
        options = dict(request_overrides={'timeout': 20}, num_threadings=1)
        results = client.search(keyword='intitle:"440 Sine wave.ogg"', **options)
        for item in results:
            url = urlsplit(item.download_url)
            if (url.scheme, url.hostname, url.path) != (
                'https', 'upload.wikimedia.org', '/wikipedia/commons/9/91/440_Sine_wave.ogg'
            ):
                continue
            info = item.raw_data['search']['imageinfo'][0]
            license_name = info['extmetadata']['LicenseShortName']['value']
            if license_name != 'CC0':
                raise ValueError(f'样本许可已变化，停止下载 ({license_name})')
            saved = client.download([item], auto_supplement_song=False, **options)
            if len(saved) != 1:
                raise ValueError('musicdl 未能下载自检样本')
            path = Path(saved[0].save_path)
            if path.stat().st_size != info['size']:
                raise ValueError('样本大小与元数据不符')
            raw = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
                'format=duration:stream=codec_name', '-of', 'json', str(path)], timeout=15)
            probe = json.loads(raw)
            duration = float(probe['format']['duration'])
            codec = probe['streams'][0]['codec_name']
            if not 9.9 < duration < 10.1 or codec != 'vorbis':
                raise ValueError('样本时长或编码异常')
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(path),
                            '-f', 'null', '-'], check=True, timeout=15)
            return dict(musicdl=version('musicdl'), sample='440 Sine wave.ogg', license=license_name,
                        seconds=duration, codec=codec, bytes=path.stat().st_size, decoded=True)
        raise ValueError('没有取得指定的 Wikimedia Commons 样本，请检查网络和源站响应')
