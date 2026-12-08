# COSC 4377 Wi-Fi RSSI Ranging

The Windows laptop scans nearby Wi-Fi access points and estimates its distance to two of them. The Android app displays the laptop's measurements over the local network. The phone can stay in place while you move the laptop during a trial.

## Run the Windows scanner

1. Enable Wi-Fi and connect the laptop and phone to the same trusted network. The laptop can measure nearby APs without joining them.
2. From this directory, start the server with Python 3.10 or later. It uses only the standard library.

   ```powershell
   python server.py
   ```

3. Open [the laptop controls](http://127.0.0.1:8765/) on the laptop. The first scan with at least two APs selects the strongest two. Change either selection and click **Apply selection** at any time. The hardware addresses (BSSIDs) distinguish APs that share an SSID.
4. Run `ipconfig` and copy the **IPv4 Address** under the laptop's Wi-Fi adapter. If Windows Firewall asks about Python, allow it on the private network used for the demonstration. The phone needs inbound TCP port **8765** on the laptop. Some guest Wi-Fi networks block communication between devices.

If the scanner reports access denied, open **Settings → Privacy & security → Location**, enable **Location services** and desktop app location access, and accept the prompt if shown. [Microsoft Wi-Fi access and location documentation](https://learn.microsoft.com/en-us/windows/win32/nativewifi/wi-fi-access-location-changes)

## Run the Android app

1. Open the `android` folder as a project in Android Studio. The build uses JDK 17 or later, Android SDK Platform 37, and Android SDK Build-Tools 36.0.0. The app supports Android 8.0 and later.
2. Run the `app` configuration on a connected Android phone, or build the debug APK with the included wrapper.

   ```powershell
   cd android
   .\gradlew.bat :app:assembleDebug
   ```

   The APK is at `android/app/build/outputs/apk/debug/app-debug.apk` relative to the project directory.
3. Enter the laptop address in the app, for example `192.168.1.20:8765`, and tap **Connect**. For the Android Studio emulator, use `10.0.2.2:8765`. The app remembers the address.
4. Select a different pair on the laptop. The phone polls once per second while the app is visible. New RSSI measurements normally arrive every five seconds. A missing AP stays selected and shows unavailable measurements until it returns or you replace it.

If a scan misses some APs, APs from recent scans remain selectable for one minute. **Waiting for RSSI** means you can select that AP now and its distance will appear when Windows reports a usable measurement. Windows can also supply RSSI directly for the AP currently connected to the laptop, even when a background scan misses it.

The app uses local HTTP for the demonstration. Devices that can reach the laptop's port can read the selected AP measurements. Change the selection from the laptop's loopback dashboard.

## Distance model and calibration

The server reads per-BSSID RSSI in dBm directly from [Windows Native Wi-Fi](https://learn.microsoft.com/en-us/windows/win32/api/wlanapi/ns-wlanapi-wlan_bss_entry). It estimates one distance per AP with the log-distance path-loss model:

```text
distance_m = 10 ^ ((RSSI_at_1m_dBm - measured_RSSI_dBm) / (10 * path_loss_exponent))
```

The defaults are **−45 dBm** at one meter and a path-loss exponent of **2.5**. At those settings, −45 dBm gives 1 m and −70 dBm gives 10 m. Measure RSSI at a known one-meter distance in your test environment and set `--reference-dbm` to your measured reference. Use `--exponent` to adjust the slope when you have measurements at additional known distances. The supplied calibration applies to both APs. Walls, antenna orientation, and multipath can substantially affect the estimates.

```powershell
python server.py --reference-dbm -47 --exponent 2.8 --interval 5
```

## Test without a Wi-Fi adapter

```powershell
python -m unittest -v
python server.py --demo --interval 2
```

Demo mode serves three simulated APs with changing RSSI values, including two with the same name. Use the same laptop controls and app connection steps. Both screens label demo data.
