#!/usr/bin/env bash
# 构建 jm.exe 并做校验（哈希确认替换成功），失败即非零退出。
# 用法: bash build.sh            # 仅构建
#       bash build.sh --release  # 构建 + 上传 GitHub Release
set -euo pipefail
cd "$(dirname "$0")"

# 优先用项目 env 虚拟环境的解释器（pytest/PyInstaller 装在这里），否则回退 PATH 里的 python；
# 避免裸 python 用到系统解释器、依赖缺失时静默失败
if [ -x "env/Scripts/python.exe" ]; then
  PY="env/Scripts/python.exe"
elif [ -x "env/bin/python" ]; then
  PY="env/bin/python"
else
  PY="python"
fi

if [ "${SKIP_TESTS:-0}" != "1" ]; then
  echo "== 0/3 测试（发版门禁，SKIP_TESTS=1 可跳过）=="
  "$PY" -m pytest -q || { echo "✗ 测试未通过，中止构建"; exit 1; }
fi

echo "== 1/3 关闭运行中的 jm.exe =="
taskkill //F //IM jm.exe 2>/dev/null || true
sleep 2

# 打包 ripgrep（grep 加速 10-100×，编程场景最高频工具）。vendor/rg.exe 已存在则跳过；
# 下载失败则不带 rg 构建（grep 回退纯 Python，功能不受影响）。rg 双许可 MIT/Unlicense。
RG_BIN="vendor/rg.exe"
if [ "${SKIP_RG:-0}" != "1" ] && [ ! -f "$RG_BIN" ]; then
  echo "== 获取 ripgrep（随包分发）=="
  mkdir -p vendor
  RG_VER=14.1.1
  RG_ZIP="ripgrep-${RG_VER}-x86_64-pc-windows-msvc.zip"
  # 直连 GitHub 优先，失败回退国内镜像（gh-proxy.com）
  RG_URLS=(
    "https://github.com/BurntSushi/ripgrep/releases/download/${RG_VER}/${RG_ZIP}"
    "https://gh-proxy.com/https://github.com/BurntSushi/ripgrep/releases/download/${RG_VER}/${RG_ZIP}"
  )
  GOT=0
  for u in "${RG_URLS[@]}"; do
    if curl -sL --max-time 60 "$u" -o vendor/rg.zip \
        && "$PY" -c "import zipfile; zipfile.ZipFile('vendor/rg.zip').getinfo('ripgrep-${RG_VER}-x86_64-pc-windows-msvc/rg.exe')" 2>/dev/null; then
      GOT=1; break
    fi
    rm -f vendor/rg.zip
  done
  if [ "$GOT" = "1" ]; then
    "$PY" -c "import zipfile; z=zipfile.ZipFile('vendor/rg.zip'); \
      open('vendor/rg.exe','wb').write([z.read(n) for n in z.namelist() if n.endswith('rg.exe')][0])"
    rm -f vendor/rg.zip
    echo "✓ 已获取 rg.exe（$(stat -c%s vendor/rg.exe 2>/dev/null || echo ?) 字节）"
  else
    echo "⚠ 下载失败，本次构建不带 rg（grep 回退纯 Python；可手动放 vendor/rg.exe）"
    rm -f vendor/rg.zip
  fi
fi

echo "== 2/3 构建 =="
RG_ARG=()
if [ -f "$RG_BIN" ]; then
  RG_ARG=(--add-binary "$RG_BIN;.")
fi
"$PY" -m PyInstaller --onefile --windowed --name jm \
  --collect-all jiter \
  "${RG_ARG[@]}" \
  --distpath dist-new --workpath build-new app.py --noconfirm > ._build.log 2>&1 \
  || { echo "构建失败:"; tail -5 ._build.log; rm -f ._build.log; exit 1; }

NEW=$(md5sum dist-new/jm.exe | cut -d' ' -f1)
cp dist-new/jm.exe dist/jm.exe || { echo "复制失败（文件被占用？）"; exit 1; }
CUR=$(md5sum dist/jm.exe | cut -d' ' -f1)
if [ "$NEW" != "$CUR" ]; then
  echo "✗ 校验失败：dist/jm.exe 哈希与新构建不一致（$NEW vs $CUR）"
  exit 1
fi
# 不再把 .env 复制进 dist/——凭据从安装目录 .env 或系统环境变量读取，
# 复制真实 Key 到打包目录会导致分发时泄露（见 config.py 凭据独立存储说明）
rm -rf dist-new build-new ._build.log
echo "✓ 构建完成并通过哈希校验: $NEW"
ls -la dist/jm.exe | awk '{printf "  dist/jm.exe  %.1f MB  %s %s %s\n", $5/1048576, $6, $7, $8}'

if [ "${1:-}" = "--release" ]; then
  echo "== 3/3 上传 Release 资产 =="
  export GH_TOKEN=$(printf "protocol=https\nhost=github.com\n" | git credential fill 2>/dev/null | grep '^password=' | cut -d= -f2-)
  [ -n "$GH_TOKEN" ] || { echo "未取到 GitHub 凭据"; exit 1; }
  # 按资产名精确匹配 jm.exe（固定删"第一个资产"在多资产时会删错对象）
  AID=$(curl -s -H "Authorization: token $GH_TOKEN" \
        https://api.github.com/repos/zzq-p/jm/releases/latest \
        | "$PY" -c "import json,sys; d=json.load(sys.stdin); a=[x for x in d.get('assets',[]) if x.get('name')=='jm.exe']; print(a[0]['id'] if a else '')")
  [ -n "$AID" ] && curl -s -X DELETE -H "Authorization: token $GH_TOKEN" \
      "https://api.github.com/repos/zzq-p/jm/releases/assets/$AID" -o /dev/null
  RID=$(curl -s -H "Authorization: token $GH_TOKEN" \
        https://api.github.com/repos/zzq-p/jm/releases/latest \
        | "$PY" -c "import json,sys; print(json.load(sys.stdin).get('id',''))")
  [ -n "$RID" ] || { echo "未找到 Release（先在 GitHub 上创建）"; exit 1; }
  curl -s -X POST -H "Authorization: token $GH_TOKEN" \
       -H "Content-Type: application/octet-stream" \
       --data-binary @dist/jm.exe \
       "https://uploads.github.com/repos/zzq-p/jm/releases/$RID/assets?name=jm.exe" \
       --max-time 570 \
    | "$PY" -c "import json,sys; d=json.load(sys.stdin); print('✓ 资产已上传:', d.get('state'), round(d.get('size',0)/1048576,1), 'MB')"
fi
