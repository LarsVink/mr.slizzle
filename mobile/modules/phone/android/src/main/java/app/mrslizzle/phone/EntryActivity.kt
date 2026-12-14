package app.mrslizzle.phone

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import kotlin.concurrent.thread

/**
 * The door for what comes from outside: something shared from another app, or the way back from Google's page.
 * It keeps that for the app and opens the app as if its icon was tapped. The app itself doesn't receive it, because
 * Android drops such things while an app is starting, and hands old ones out again when it reopens an app.
 */
open class EntryActivity : Activity() {
  override fun onCreate(state: Bundle?) {
    super.onCreate(state)
    val arrived = intent
    if (state != null || arrived == null) return finish()
    thread {
      when (arrived.action) {
        Intent.ACTION_SEND -> Arrivals.share(applicationContext, arrived)
        Intent.ACTION_VIEW -> if (this is WidgetActivity) Arrivals.widget(arrived.data?.host) else Arrivals.calendar(arrived.dataString)
      }
      runOnUiThread {
        packageManager.getLaunchIntentForPackage(packageName)?.let {
          startActivity(it.addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP)) // also closes Google's page
        }
        finish()
      }
    }
  }
}
