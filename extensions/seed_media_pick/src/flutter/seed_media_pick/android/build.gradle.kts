// 形は android_file_picker 2.1.3 の物に合わせた（Flet 1.1.0 の Android の雛形: AGP 8、android.newDsl=false、
// android.builtInKotlin=false で通っている形）。androidx は exifinterface だけ（HEIC を直した JPEG に EXIF を写す）。
import com.android.build.gradle.LibraryExtension
import groovy.lang.GroovyObject
import org.gradle.kotlin.dsl.configure
import org.gradle.kotlin.dsl.withGroovyBuilder

group = "dev.aiseed.seed_media_pick"
version = "0.1.0"

buildscript {
    repositories {
        google()
        mavenCentral()
    }

    dependencies {
        classpath("com.android.tools.build:gradle:8.5.2")
        classpath("org.jetbrains.kotlin:kotlin-gradle-plugin:1.8.22")
    }
}

rootProject.allprojects {
    repositories {
        google()
        mavenCentral()
    }
}

fun GroovyObject.intProperty(name: String): Int {
    val value = getProperty(name)
    return when (value) {
        is Number -> value.toInt()
        is String -> value.toInt()
        else -> error("Property '$name' is not an Int-compatible value: $value")
    }
}

val agpVersion = com.android.Version.ANDROID_GRADLE_PLUGIN_VERSION
    .substringBefore('.')
    .toInt()
val builtInKotlinProperty = providers.gradleProperty("android.builtInKotlin").orNull
val isBuiltInKotlinEnabled = agpVersion >= 9 &&
    (builtInKotlinProperty == null || builtInKotlinProperty.toBoolean())
val shouldApplyKotlinAndroidPlugin = agpVersion < 9 || !isBuiltInKotlinEnabled

apply(plugin = "com.android.library")
if (shouldApplyKotlinAndroidPlugin) {
    apply(plugin = "org.jetbrains.kotlin.android")
}

val flutterExtension = extensions.getByName("flutter") as GroovyObject
val flutterCompileSdkVersion = flutterExtension.intProperty("compileSdkVersion")

configure<LibraryExtension> {
    compileSdk = flutterCompileSdkVersion
    namespace = "dev.aiseed.seed_media_pick"

    defaultConfig {
        minSdk = 21
    }

    sourceSets {
        getByName("main") {
            java.srcDirs("src/main/kotlin")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    if (shouldApplyKotlinAndroidPlugin) {
        withGroovyBuilder {
            "kotlinOptions" {
                setProperty("jvmTarget", JavaVersion.VERSION_17.toString())
            }
        }
    }
}

// 1.4.2 は、アプリに既に入る版（Flutter の embedding が 1.4.1、camera_android_camerax の camera-core 1.6.2 が 1.4.2 を
// 引く）。同じ版にして、アプリの組みで解く版を変えない。apply(plugin = ...) の形なので implementation の口は add で書く
dependencies {
    add("implementation", "androidx.exifinterface:exifinterface:1.4.2")
}
