import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// Release signing: put keystore.properties next to settings.gradle.kts (it is git-ignored). When the
// file is missing, release builds are simply left unsigned instead of failing.
val keystoreProperties = Properties()
val keystorePropertiesFile = rootProject.file("keystore.properties")
if (keystorePropertiesFile.exists()) {
    keystorePropertiesFile.inputStream().use { keystoreProperties.load(it) }
}

val serverUrl: String = (project.findProperty("pesapilotUrl") as String?) ?: "https://pesapilot.duckdns.org"
val whatsappNumber: String = ((project.findProperty("pesapilotWhatsapp") as String?) ?: "").filter { it.isDigit() }

android {
    namespace = "com.pesapilot.sync"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.pesapilot.sync"
        minSdk = 26
        targetSdk = 35
        versionCode = 10
        versionName = "1.0.0"
        buildConfigField("String", "SERVER_URL", "\"${serverUrl.trimEnd('/')}\"")
        buildConfigField("String", "WHATSAPP_NUMBER", "\"$whatsappNumber\"")
    }

    signingConfigs {
        if (keystorePropertiesFile.exists()) {
            create("release") {
                storeFile = rootProject.file(keystoreProperties.getProperty("storeFile"))
                storePassword = keystoreProperties.getProperty("storePassword")
                keyAlias = keystoreProperties.getProperty("keyAlias")
                keyPassword = keystoreProperties.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (keystorePropertiesFile.exists()) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        buildConfig = true
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.work:work-runtime:2.9.1")
}
