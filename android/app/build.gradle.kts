plugins {
    id("com.android.application") version "9.5.1"
}

android {
    namespace = "edu.cosc4377.wifiranging"
    compileSdk = 37

    defaultConfig {
        applicationId = "edu.cosc4377.wifiranging"
        minSdk = 26
        // API 36 retains LAN access through INTERNET on Android 17.
        targetSdk = 36
        versionCode = 1
        versionName = "1.0"
    }
}
