// SPDX-License-Identifier: AGPL-3.0-or-later
package dev.aiseed.seed_media_pick

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.ext.SdkExtensions
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.util.Log
import android.webkit.MimeTypeMap
import io.flutter.embedding.engine.plugins.FlutterPlugin
import io.flutter.embedding.engine.plugins.activity.ActivityAware
import io.flutter.embedding.engine.plugins.activity.ActivityPluginBinding
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import io.flutter.plugin.common.PluginRegistry
import java.io.File

/**
 * 写真ライブラリーから写真と動画を選び、アプリの一時の場所（cacheDir/seed-pick）にバイトのまま写して道を返す。
 *
 * - 写真の選び手（MediaStore.ACTION_PICK_IMAGES）が在れば、それに位置を求める印
 *   （EXTRA_REQUEST_LOCATION_METADATA_ACCESS）を付けて開く。印を知らない古い選び手は印を見ない。
 * - 無ければ ACTION_OPEN_DOCUMENT。ACCESS_MEDIA_LOCATION を求め、MediaStore.getMediaUri と
 *   setRequireOriginal で元（場所を外さない物）を開く。開けなければ、そのままの URI で開く。
 *
 * 返す物は一つずつ {"path", "kind": "photo" | "video", "original": true | false | null}。
 */
class SeedMediaPickPlugin : FlutterPlugin, MethodChannel.MethodCallHandler, ActivityAware,
    PluginRegistry.ActivityResultListener, PluginRegistry.RequestPermissionsResultListener {

    companion object {
        private const val TAG = "SeedMediaPick"
        private const val CHANNEL = "dev.aiseed.seed/media_pick"
        private const val REQUEST_PICK = 0x5EE1
        private const val REQUEST_PERMISSION = 0x5EE2
        private const val FOLDER = "seed-pick"

        // MediaStore.EXTRA_REQUEST_LOCATION_METADATA_ACCESS。どの SDK でも通るよう、文字のまま書く
        private const val EXTRA_LOCATION = "android.provider.extra.REQUEST_LOCATION_METADATA_ACCESS"
    }

    private var channel: MethodChannel? = null
    private var context: Context? = null
    private var binding: ActivityPluginBinding? = null
    private var pending: MethodChannel.Result? = null
    private var max = 6
    private var usedPicker = false
    private val main = Handler(Looper.getMainLooper())

    // ---------------------------------------------------------------- 繋ぐ

    override fun onAttachedToEngine(b: FlutterPlugin.FlutterPluginBinding) {
        context = b.applicationContext
        channel = MethodChannel(b.binaryMessenger, CHANNEL).also { it.setMethodCallHandler(this) }
    }

    override fun onDetachedFromEngine(b: FlutterPlugin.FlutterPluginBinding) {
        channel?.setMethodCallHandler(null)
        channel = null
        context = null
    }

    override fun onAttachedToActivity(b: ActivityPluginBinding) {
        binding = b
        b.addActivityResultListener(this)
        b.addRequestPermissionsResultListener(this)
    }

    override fun onDetachedFromActivityForConfigChanges() = onDetachedFromActivity()

    override fun onReattachedToActivityForConfigChanges(b: ActivityPluginBinding) = onAttachedToActivity(b)

    override fun onDetachedFromActivity() {
        binding?.removeActivityResultListener(this)
        binding?.removeRequestPermissionsResultListener(this)
        binding = null
    }

    // ---------------------------------------------------------------- 呼ばれる

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "pick" -> {
                val activity = binding?.activity
                if (activity == null) {
                    result.error("no_activity", "no foreground activity", null)
                    return
                }
                if (pending != null) {
                    result.error("busy", "a pick is already open", null)
                    return
                }
                max = (call.argument<Int>("max") ?: 6).coerceAtLeast(1)
                pending = result
                try {
                    start(activity)
                } catch (e: Exception) {
                    pending = null
                    result.error("pick_failed", e.message, null)
                }
            }
            "clear" -> {
                context?.let { File(it.cacheDir, FOLDER).deleteRecursively() }
                result.success(null)
            }
            else -> result.notImplemented()
        }
    }

    private fun start(activity: Activity) {
        if (pickerAvailable()) {
            openPicker(activity)
        } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q &&
            activity.checkSelfPermission(Manifest.permission.ACCESS_MEDIA_LOCATION) != PackageManager.PERMISSION_GRANTED
        ) {
            // 許しの答え（onRequestPermissionsResult）の後に開く。許されなくても開く（場所の無い写真として入る）
            activity.requestPermissions(arrayOf(Manifest.permission.ACCESS_MEDIA_LOCATION), REQUEST_PERMISSION)
        } else {
            openDocuments(activity)
        }
    }

    /** 写真の選び手が在るか（Android 13 以上、または 11・12 で SDK の拡張 R が 2 以上）。 */
    private fun pickerAvailable(): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) return true
        return Build.VERSION.SDK_INT >= Build.VERSION_CODES.R &&
            SdkExtensions.getExtensionVersion(Build.VERSION_CODES.R) >= 2
    }

    private fun openPicker(activity: Activity) {
        // 種類を付けなければ、写真と動画の両方が出る
        val intent = Intent(MediaStore.ACTION_PICK_IMAGES)
        val limit = minOf(max, MediaStore.getPickImagesMaxLimit())
        if (limit > 1) intent.putExtra(MediaStore.EXTRA_PICK_IMAGES_MAX, limit) // 1 は渡さない（一枚の時は付けない決まり）
        intent.putExtra(EXTRA_LOCATION, true)
        usedPicker = true
        activity.startActivityForResult(intent, REQUEST_PICK)
    }

    private fun openDocuments(activity: Activity) {
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
            putExtra(Intent.EXTRA_MIME_TYPES, arrayOf("image/*", "video/*"))
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, max > 1)
        }
        usedPicker = false
        activity.startActivityForResult(intent, REQUEST_PICK)
    }

    override fun onRequestPermissionsResult(code: Int, permissions: Array<out String>, results: IntArray): Boolean {
        if (code != REQUEST_PERMISSION) return false
        val activity = binding?.activity
        if (activity == null) {
            finish(emptyList())
            return true
        }
        try {
            openDocuments(activity)
        } catch (e: Exception) {
            pending?.error("pick_failed", e.message, null)
            pending = null
        }
        return true
    }

    override fun onActivityResult(code: Int, resultCode: Int, data: Intent?): Boolean {
        if (code != REQUEST_PICK) return false
        if (resultCode != Activity.RESULT_OK || data == null) {
            finish(emptyList())
            return true
        }
        val uris = mutableListOf<Uri>()
        val clip = data.clipData
        if (clip != null) {
            for (i in 0 until clip.itemCount) clip.getItemAt(i).uri?.let { uris.add(it) }
        } else {
            data.data?.let { uris.add(it) }
        }
        val ctx = context
        if (ctx == null) {
            finish(emptyList())
            return true
        }
        val picker = usedPicker
        // 写すのは画面の糸の外で（大きな動画もある）
        Thread {
            val dir = File(ctx.cacheDir, FOLDER).apply { mkdirs() }
            val items = uris.take(max).mapIndexedNotNull { i, uri -> copy(ctx, dir, i, uri, picker) }
            main.post { finish(items) }
        }.start()
        return true
    }

    private fun finish(items: List<Map<String, Any?>>) {
        val r = pending ?: return
        pending = null
        r.success(items)
    }

    // ---------------------------------------------------------------- 写す

    private fun copy(ctx: Context, dir: File, index: Int, uri: Uri, picker: Boolean): Map<String, Any?>? {
        val resolver = ctx.contentResolver
        val mime = resolver.getType(uri) ?: ""
        val name = fileName(ctx, uri, mime)
        val kind = when {
            mime.startsWith("video/") -> "video"
            mime.startsWith("image/") -> "photo"
            name.substringAfterLast('.', "").lowercase() in setOf("mp4", "mov", "m4v") -> "video"
            else -> "photo"
        }
        val dest = File(dir, "${System.currentTimeMillis()}-$index-$name")
        var original: Boolean? = null // 写真の選び手: 本人が場所を許したかは分からない
        try {
            val stream = if (picker) {
                resolver.openInputStream(uri)
            } else if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) {
                original = true // Android 9 までは場所を外さない
                resolver.openInputStream(uri)
            } else {
                try {
                    val media = MediaStore.setRequireOriginal(MediaStore.getMediaUri(ctx, uri) ?: uri)
                    resolver.openInputStream(media).also { original = true }
                } catch (e: Exception) {
                    Log.i(TAG, "no original for $uri: ${e.message}")
                    original = false
                    resolver.openInputStream(uri)
                }
            }
            if (stream == null) return null
            stream.use { input -> dest.outputStream().use { output -> input.copyTo(output, 1024 * 1024) } }
        } catch (e: Exception) {
            Log.w(TAG, "could not copy $uri: ${e.message}")
            dest.delete()
            return null
        }
        return mapOf("path" to dest.absolutePath, "kind" to kind, "original" to original)
    }

    /** 選んだ物の名（拡張子付き）。名に拡張子が無ければ MIME から足す。道の区切りは使わない。 */
    private fun fileName(ctx: Context, uri: Uri, mime: String): String {
        var name: String? = null
        try {
            ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst() && !c.isNull(0)) name = c.getString(0)
            }
        } catch (e: Exception) {
            Log.i(TAG, "no name for $uri: ${e.message}")
        }
        var out = (name ?: "item").replace('/', '_').replace('\\', '_').trimStart('.')
        if (out.isEmpty()) out = "item"
        if (!out.contains('.')) {
            val ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(mime)
            if (ext != null) out = "$out.$ext"
        }
        return out
    }
}
