import urllib.request
import zipfile
import os
import shutil

url = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
zip_path = "ffmpeg.zip"
extract_dir = "ffmpeg_extracted"

print(f"Downloading FFmpeg from {url}...")
urllib.request.urlretrieve(url, zip_path)

print("Extracting...")
with zipfile.ZipFile(zip_path, 'r') as zip_ref:
    zip_ref.extractall(extract_dir)

# Find ffmpeg.exe
ffmpeg_exe_path = None
for root, dirs, files in os.walk(extract_dir):
    if "ffmpeg.exe" in files:
        ffmpeg_exe_path = os.path.join(root, "ffmpeg.exe")
        break

if ffmpeg_exe_path:
    print(f"Found ffmpeg.exe at {ffmpeg_exe_path}. Moving to current directory...")
    shutil.copy(ffmpeg_exe_path, "ffmpeg.exe")
else:
    print("Error: ffmpeg.exe not found in downloaded zip.")

print("Cleaning up...")
os.remove(zip_path)
shutil.rmtree(extract_dir)
print("FFmpeg download complete.")
