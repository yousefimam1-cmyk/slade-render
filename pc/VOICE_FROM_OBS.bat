@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
rem Slade's clean solo voice from the recent OBS recordings (track 2 = mic alone, since Nov 5 2026).
rem Audio only (no video decode): track 2 -> cut silences -> highpass + denoise + loudness -> Videos\Voice\slade_voice_<date>.flac
rem Each recording gives at most 15 min of speech; total capped by the number of recordings listed below.
set "SRC=%USERPROFILE%\Videos\OBS Streams"
set "OUT=%USERPROFILE%\Videos\Voice"
if not exist "%OUT%" mkdir "%OUT%"
where ffmpeg >nul 2>&1 || (echo ffmpeg not found & if not defined SLADE_HUB pause & exit /b 1)
set N=0
for %%F in ("2026-11-27 14-43-02" "2026-12-03 23-14-23" "2026-12-06 23-52-51" "2026-12-07 20-55-39") do (
  if exist "%SRC%\%%~F.mp4" (
    set /a N+=1
    echo [!N!] %%~F
    ffmpeg -hide_banner -v error -y -i "%SRC%\%%~F.mp4" -map 0:a:1 -vn -ac 1 -ar 44100 ^
      -af "highpass=f=70,silenceremove=start_periods=1:start_threshold=-45dB:stop_periods=-1:stop_duration=0.6:stop_threshold=-45dB,afftdn=nf=-25,loudnorm=I=-18:TP=-1.5:LRA=11" ^
      -t 900 -c:a flac "%OUT%\part_!N!.flac" || echo   failed on %%~F
  )
)
if exist "%OUT%\list.txt" del "%OUT%\list.txt"
for %%P in ("%OUT%\part_*.flac") do echo file '%%~nxP'>>"%OUT%\list.txt"
pushd "%OUT%"
ffmpeg -hide_banner -v error -y -f concat -safe 0 -i list.txt -c copy slade_voice_tft.flac && del part_*.flac list.txt
ffmpeg -hide_banner -v error -y -i slade_voice_tft.flac -t 180 slade_voice_tft_3min.flac
popd
echo DONE: "%OUT%\slade_voice_tft.flac"  (and a 3-min version for an Instant Voice Clone)
if not defined SLADE_HUB pause
exit /b 0
