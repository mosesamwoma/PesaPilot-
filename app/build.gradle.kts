plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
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
        versionCode = 5
        versionName = "1.3.0"
        buildConfigField("String", "SERVER_URL", "\"${serverUrl.trimEnd('/')}\"")
        buildConfigField("String", "WHATSAPP_NUMBER", "\"$whatsappNumber\"")
    }

    buildTypes {
        release {
            isMinifyEnabled = false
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
