import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}



val keystoreProperties = Properties()
val keystorePropertiesFile = rootProject.file("keystore.properties")
if (keystorePropertiesFile.exists()) {
    keystorePropertiesFile.inputStream().use { keystoreProperties.load(it) }
}

val serverUrl: String = (project.findProperty("pesapilotUrl") as String?) ?: "https://pesapilot.duckdns.org"
val whatsappNumber: String = ((project.findProperty("pesapilotWhatsapp") as String?) ?: "").filter { it.isDigit() }
val appVersionName = "1.0.0"

android {
    namespace = "com.pesapilot.sync"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.pesapilot.sync"
        minSdk = 26
        targetSdk = 35
        versionCode = 1
        versionName = appVersionName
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

if (keystorePropertiesFile.exists()) {
    val copySignedReleaseApk = tasks.register<Copy>("copySignedReleaseApk") {
        from(layout.buildDirectory.file("outputs/apk/release/app-release.apk"))
        into(layout.buildDirectory.dir("outputs/apk/release"))
        rename { "PesaPilot-$appVersionName.apk" }
    }

    tasks.matching { it.name == "assembleRelease" }.configureEach {
        finalizedBy(copySignedReleaseApk)
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.work:work-runtime:2.9.1")
}
