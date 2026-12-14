package app.mrslizzle.phone

import android.app.AppOpsManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.Context
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.os.Build
import android.os.Process

internal class ScreenTime(private val context: Context, private val usage: UsageStatsManager) {
  private companion object {
    const val MINUTE = 60_000L
    const val LOOK_BACK = 4 * 60 * MINUTE
    const val BREAK = 3 * MINUTE // a short look at something else doesn't end it
    const val WEEK = 7 * 24 * 60 * MINUTE
    const val USED = 5 * MINUTE

    // Apps made to keep scrolling, ticked to begin with. Messaging and music are not in here on purpose.
    val ENDLESS = setOf(
      "com.instagram.android", "com.instagram.barcelona", "com.zhiliaoapp.musically", "com.ss.android.ugc.trill",
      "com.facebook.katana", "com.facebook.lite", "com.twitter.android", "com.reddit.frontpage", "com.google.android.youtube",
      "com.snapchat.android", "com.pinterest", "com.tumblr", "xyz.blueskyweb.app", "tv.twitch.android.app", "com.ninegag.android.app",
      "org.joinmastodon.android", "com.linkedin.android",
    )
  }

  fun allowed(): Boolean {
    val ops = context.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
    val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
      ops.unsafeCheckOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), context.packageName)
    } else {
      @Suppress("DEPRECATION")
      ops.checkOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), context.packageName)
    }
    return mode == AppOpsManager.MODE_ALLOWED
  }

  /** Apps someone might scroll in: the known ones that are installed, and what was used this week. Most used first. */
  fun usedApps(): List<Map<String, Any>> {
    val packages = context.packageManager
    val now = System.currentTimeMillis()
    val used = if (allowed()) usage.queryAndAggregateUsageStats(now - WEEK, now) else emptyMap()
    val home = packages.queryIntentActivities(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME), 0).map { it.activityInfo.packageName }.toSet()
    return packages.queryIntentActivities(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)
      .map { it.activityInfo.applicationInfo }
      .distinctBy { it.packageName }
      .filter { it.packageName != context.packageName && it.packageName !in home }
      .map { app -> app to (used[app.packageName]?.totalTimeInForeground ?: 0L) }
      .filter { (app, time) -> app.packageName in ENDLESS || time >= USED }
      .sortedWith(compareByDescending<Pair<ApplicationInfo, Long>> { it.first.packageName in ENDLESS }.thenByDescending { it.second })
      .map { (app, _) ->
        mapOf("id" to app.packageName, "name" to packages.getApplicationLabel(app).toString(), "endless" to (app.packageName in ENDLESS))
      }
  }

  fun minutesInARow(apps: Set<String>): Int {
    if (apps.isEmpty() || !allowed()) return 0
    val now = System.currentTimeMillis()
    val events = usage.queryEvents(now - LOOK_BACK, now) ?: return 0
    val event = UsageEvents.Event()
    var total = 0L // in the current stretch
    var ended = 0L // when the last visit to one of the apps ended
    var open: String? = null
    var screen: String? = null // of that app. Moving to its next screen pauses the previous one.
    var since = 0L

    fun close(at: Long) {
      if (open == null) return
      total += at - since
      ended = at
      open = null
    }

    while (events.getNextEvent(event)) {
      when (event.eventType) {
        UsageEvents.Event.ACTIVITY_RESUMED -> {
          val app = event.packageName
          if (app in apps) screen = event.className
          if (app == open) continue
          close(event.timeStamp)
          if (app in apps) {
            if (event.timeStamp - ended > BREAK) total = 0
            open = app
            since = event.timeStamp
          }
        }
        UsageEvents.Event.ACTIVITY_PAUSED -> if (event.packageName == open && event.className == screen) close(event.timeStamp)
        UsageEvents.Event.SCREEN_NON_INTERACTIVE, UsageEvents.Event.KEYGUARD_SHOWN, UsageEvents.Event.DEVICE_SHUTDOWN -> close(event.timeStamp)
      }
    }
    if (open != null) close(now)
    // A nudge after they have already stopped would only sting.
    return if (now - ended > MINUTE) 0 else (total / MINUTE).toInt()
  }
}
