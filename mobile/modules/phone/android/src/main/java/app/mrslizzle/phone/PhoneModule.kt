package app.mrslizzle.phone

import android.app.usage.UsageStatsManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import expo.modules.kotlin.exception.Exceptions
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition

/** The few things the app needs from Android that no library offers: what comes in from other apps, and screen time. */
class PhoneModule : Module() {
  private val context: Context
    get() = appContext.reactContext ?: throw Exceptions.ReactContextLost()
  private val screenTime: ScreenTime
    get() = ScreenTime(context, context.getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager)

  override fun definition() = ModuleDefinition {
    Name("Phone")
    Events("onArrival")

    OnCreate { Arrivals.onArrival = { sendEvent("onArrival") } }
    OnDestroy { Arrivals.onArrival = null }

    /** What another app shared, once. Null when there is nothing. */
    AsyncFunction("takeShared") { Arrivals.takeShared() }

    /** The address with which Google's page came back, once. */
    AsyncFunction("takeCalendar") { Arrivals.takeCalendar() }

    /** Where a tap on the widget leads, once. */
    AsyncFunction("takeWidget") { Arrivals.takeWidget() }

    AsyncFunction("usageAllowed") { screenTime.allowed() }

    AsyncFunction("openUsageSettings") {
      val open = { intent: Intent -> context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
      try {
        open(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS, Uri.parse("package:${context.packageName}")))
      } catch (_: Exception) { // some phones only have the whole list
        open(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS))
      }
    }

    AsyncFunction("usedApps") { screenTime.usedApps() }

    /** Minutes in a row in these apps, up to now. 0 when the phone is showing something else. */
    AsyncFunction("minutesInARow") { apps: List<String> -> screenTime.minutesInARow(apps.toSet()) }
  }
}
