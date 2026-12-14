package app.mrslizzle.phone

import android.content.ContentResolver
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.ImageDecoder
import android.net.Uri
import android.os.Build
import android.util.Base64
import java.io.ByteArrayOutputStream
import java.util.concurrent.atomic.AtomicReference

/** What came in through EntryActivity and the app still has to pick up. */
internal object Arrivals {
  private const val LONGEST_SIDE = 1568 // what Claude looks at; more is wasted
  private const val QUALITY = 80

  private val shared = AtomicReference<Map<String, Any?>?>(null)
  private val calendar = AtomicReference<String?>(null)
  private val widget = AtomicReference<String?>(null)

  /** Tells the app when it is already open. Otherwise it looks for itself when it starts. */
  @Volatile var onArrival: (() -> Unit)? = null

  fun takeShared(): Map<String, Any?>? = shared.getAndSet(null)
  fun takeCalendar(): String? = calendar.getAndSet(null)
  fun takeWidget(): String? = widget.getAndSet(null)

  /** The address Google sent the browser back to. */
  fun calendar(address: String?) {
    calendar.set(address)
    onArrival?.invoke()
  }

  /** What was tapped on the widget. */
  fun widget(where: String?) {
    widget.set(where)
    onArrival?.invoke()
  }

  /** Text, a link or a picture from another app. A picture takes a moment, so not on the main thread. */
  fun share(context: Context, intent: Intent) {
    val text = intent.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString()?.trim().orEmpty()
    val title = (intent.getStringExtra(Intent.EXTRA_SUBJECT) ?: intent.getStringExtra(Intent.EXTRA_TITLE))?.trim().orEmpty()
    val isPicture = intent.type?.startsWith("image/") == true
    shared.set(mapOf("text" to text, "title" to title, "isPicture" to isPicture, "picture" to if (isPicture) picture(context, intent) else null))
    onArrival?.invoke()
  }

  private fun stream(intent: Intent): Uri? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
    intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
  } else {
    @Suppress("DEPRECATION")
    intent.getParcelableExtra(Intent.EXTRA_STREAM)
  }

  /** A smaller JPEG in base64, or null when it can't be read. */
  private fun picture(context: Context, intent: Intent): String? = try {
    val uri = stream(intent)
    if (uri == null || uri.scheme != ContentResolver.SCHEME_CONTENT || Build.VERSION.SDK_INT < Build.VERSION_CODES.P) {
      null
    } else {
      // ImageDecoder also turns the picture the right way up.
      val bitmap = ImageDecoder.decodeBitmap(ImageDecoder.createSource(context.contentResolver, uri)) { decoder, info, _ ->
        decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
        val longest = maxOf(info.size.width, info.size.height)
        if (longest > LONGEST_SIDE) {
          decoder.setTargetSize(
            maxOf(1, info.size.width * LONGEST_SIDE / longest),
            maxOf(1, info.size.height * LONGEST_SIDE / longest),
          )
        }
      }
      val bytes = ByteArrayOutputStream()
      bitmap.compress(Bitmap.CompressFormat.JPEG, QUALITY, bytes)
      bitmap.recycle()
      Base64.encodeToString(bytes.toByteArray(), Base64.NO_WRAP)
    }
  } catch (_: Exception) {
    null
  }
}
