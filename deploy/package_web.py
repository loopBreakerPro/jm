"""生成纯源码上传包；不递归打包开发目录，不包含本地设置或历史。"""
import argparse
import hashlib
import io
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def package(destination):
    modules = """agent app analyze compact config diagnose eval handoff hooks journal mcp
    plan redact review sandbox session snapshot stdin_broker team tools trust
    web_api web_app web_auth web_config web_engine web_healthcheck web_workspaces configure_web""".split()
    files = [ROOT / (name + '.py') for name in modules]
    files += [ROOT / name for name in (
        'Dockerfile.web', 'compose.web.yaml', '.dockerignore', '.env.web.example',
        'requirements-web.txt', 'requirements-web-test.txt', 'requirements.txt',
        'pytest.ini', 'LICENSE', 'README.md', 'docs/deploy-linux.md',
        'deploy/nginx-jm.conf.example')]
    files += list((ROOT / 'web').glob('*.js')) + list((ROOT / 'web').glob('*.html'))
    files += list((ROOT / 'tests').glob('*.py'))
    for name in ('bugfix', 'refactor-dedup', 'tdd-fib'):
        for filename in ('task.json', '_check.py'):
            files.append(ROOT / 'evals' / 'tasks' / name / filename)
    if any(not f.is_file() or f.is_symlink() for f in files):
        raise ValueError('打包文件缺失或存在符号链接')
    manifest = []
    with tarfile.open(destination, 'w:gz') as archive:
        for f in sorted(set(files)):
            rel = f.relative_to(ROOT).as_posix()
            data = f.read_bytes()
            # Linux脚本与配置统一UTF-8/LF；保留许可证文本内容。
            if b'\x00' in data:
                raise ValueError('意外的二进制文件: ' + rel)
            data = data.replace(b'\r\n', b'\n')
            info = tarfile.TarInfo('jm-web/' + rel)
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
            manifest.append(hashlib.sha256(data).hexdigest() + '  ' + rel)
        data = ('\n'.join(manifest) + '\n').encode()
        info = tarfile.TarInfo('jm-web/MANIFEST.sha256')
        info.size = len(data)
        info.mode = 0o644
        archive.addfile(info, io.BytesIO(data))
    digest = hashlib.sha256(Path(destination).read_bytes()).hexdigest()
    Path(str(destination) + '.sha256').write_text(digest + '  ' + Path(destination).name + '\n', encoding='ascii')
    print('PACKAGE:', destination)
    print('FILES:', len(manifest), 'BYTES:', Path(destination).stat().st_size)
    print('SHA256:', digest)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('destination', type=Path)
    package(parser.parse_args().destination)
