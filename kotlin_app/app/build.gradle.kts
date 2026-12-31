import java.util.Properties

plugins {
    id("com.android.application")
}

val keystoreProperties = Properties()
val keystorePropertiesFile = rootProject.file("keystore.properties")
if (keystorePropertiesFile.exists()) {
    keystorePropertiesFile.inputStream().use { keystoreProperties.load(it) }
}

val serverUrl: String = (project.findProperty("pesapilotUrl") as String?) ?: "https://pesapilot.duckdns.org"
val whatsappNumber: String = ((project.findProperty("pesapilotWhatsapp") as String?) ?: "").filter { it.isDigit() }
val appVersionName = "1.0.2"

android {
    namespace = "com.pesapilot.sync"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.pesapilot.sync"
        minSdk = 26
        targetSdk = 35
        versionCode = 3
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

    kotlin {
        compilerOptions {
            jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
        }
    }

    buildFeatures {
        buildConfig = true
    }
}

if (keystorePropertiesFile.exists()) {
    val copySignedReleaseApk = tasks.register<Copy>("copySignedReleaseApk") {
        from(layout.buildDirectory.file("outputs/apk/release/app-release.apk"))
        into(layout.buildDirectory.dir("outputs/official"))
        rename { "PesaPilot-$appVersionName.apk" }
    }

    tasks.matching { it.name == "assembleRelease" }.configureEach {
        finalizedBy(copySignedReleaseApk)
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.20.0")
    implementation("androidx.appcompat:appcompat:1.8.0")
    implementation("androidx.work:work-runtime:2.12.0")
}
