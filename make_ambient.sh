#!/bin/sh
# Generates music/01_ambient_test.mp3: 30s gentle C-major ambient pad (LAB test track).
set -e
cd "$(dirname "$0")"
ffmpeg -hide_banner -loglevel error -y \
  -f lavfi -i "sine=frequency=130.81:duration=30" \
  -f lavfi -i "sine=frequency=196.00:duration=30" \
  -f lavfi -i "sine=frequency=261.63:duration=30" \
  -f lavfi -i "sine=frequency=329.63:duration=30" \
  -f lavfi -i "sine=frequency=392.00:duration=30" \
  -filter_complex "[0]volume=0.5[a];[1]volume=0.35[b];[2]volume=0.3[c];[3]volume=0.22[d];[4]volume=0.18[e];[a][b][c][d][e]amix=inputs=5:normalize=0,tremolo=f=0.15:d=0.35,lowpass=f=2500,aecho=0.8:0.7:60|120:0.3|0.2,afade=t=in:st=0:d=3,afade=t=out:st=26:d=4,volume=3.0,aformat=channel_layouts=stereo" \
  -c:a libmp3lame -b:a 192k music/01_ambient_test.mp3
