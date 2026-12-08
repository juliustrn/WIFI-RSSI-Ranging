package edu.cosc4377.wifiranging

import android.app.Activity
import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.text.InputType
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.text.DateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.ScheduledThreadPoolExecutor
import java.util.concurrent.TimeUnit
import kotlin.math.roundToInt

class MainActivity : Activity() {
    private val executor = ScheduledThreadPoolExecutor(1).apply { removeOnCancelPolicy = true }
    private var polling: ScheduledFuture<*>? = null
    private var generation = 0
    private var endpoint: URL? = null
    private lateinit var address: EditText
    private lateinit var status: TextView
    private lateinit var cards: List<ReadingCard>
    private val backgroundColor = Color.rgb(16, 25, 35)
    private val panelColor = Color.rgb(25, 40, 55)
    private val primaryColor = Color.rgb(237, 245, 255)
    private val secondaryColor = Color.rgb(181, 199, 217)
    private val accentColor = Color.rgb(130, 228, 207)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val storedAddress = getPreferences(MODE_PRIVATE).getString("laptop_address", "").orEmpty()
        endpoint = parseEndpoint(storedAddress)
        buildScreen(savedInstanceState?.getString("address_draft") ?: storedAddress)
    }

    override fun onStart() {
        super.onStart()
        endpoint?.let(::startPolling)
    }

    override fun onStop() {
        stopPolling()
        super.onStop()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putString("address_draft", address.text.toString())
        super.onSaveInstanceState(outState)
    }

    override fun onDestroy() {
        executor.shutdownNow()
        super.onDestroy()
    }

    private fun buildScreen(initialAddress: String) {
        val content = column()
        content.setPadding(dp(22), dp(26), dp(22), dp(24))
        content.addView(label("Wi-Fi RSSI Ranging", 28, primaryColor, bold = true))
        val hintLabel = label("Laptop address", 14, secondaryColor)
        content.addView(hintLabel, row(top = 24))
        address = EditText(this).apply {
            id = View.generateViewId()
            setSingleLine()
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            imeOptions = EditorInfo.IME_ACTION_GO
            setTextColor(primaryColor)
            setHintTextColor(secondaryColor)
            hint = "192.168.1.20:8765"
            setText(initialAddress)
            setOnEditorActionListener { _, action, _ ->
                if (action == EditorInfo.IME_ACTION_GO) {
                    connect()
                    true
                } else {
                    false
                }
            }
        }
        hintLabel.labelFor = address.id
        content.addView(address, row())
        content.addView(Button(this).apply {
            setText(R.string.connect)
            isAllCaps = false
            setOnClickListener { connect() }
        }, row(top = 4))

        status = label("Enter the laptop's Wi-Fi IPv4 address to start.", 14, secondaryColor)
        content.addView(status, row(top = 16))
        cards = (1..2).map { number ->
            val card = ReadingCard(number)
            content.addView(card.view, row(top = 14))
            card
        }
        val scroll = ScrollView(this).apply {
            setBackgroundColor(backgroundColor)
            isFillViewport = true
            clipToPadding = false
            addView(content)
            setOnApplyWindowInsetsListener { view, insets ->
                if (Build.VERSION.SDK_INT >= 30) {
                    val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
                    view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
                    WindowInsets.CONSUMED
                } else {
                    @Suppress("DEPRECATION")
                    insets.apply {
                        view.setPadding(systemWindowInsetLeft, systemWindowInsetTop,
                            systemWindowInsetRight, systemWindowInsetBottom)
                    }
                }
            }
        }
        content.isFocusableInTouchMode = true
        content.requestFocus()
        setContentView(scroll)
    }

    private fun connect() {
        val input = address.text.toString().trim()
        val url = parseEndpoint(input)
        if (url == null) {
            address.error = "Enter a laptop address such as 192.168.1.20:8765."
            return
        }
        endpoint = url
        getPreferences(MODE_PRIVATE).edit().putString("laptop_address", input).apply()
        val keyboard = getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager
        keyboard.hideSoftInputFromWindow(address.windowToken, 0)
        address.clearFocus()
        startPolling(url)
    }

    private fun startPolling(url: URL) {
        stopPolling()
        val currentGeneration = generation
        status.text = getString(R.string.connecting, url.authority)
        cards.forEach { it.show(null) }
        polling = executor.scheduleWithFixedDelay({
            val result = runCatching { fetch(url) }
            runOnUiThread {
                if (generation == currentGeneration) {
                    result.fold(::display, ::displayError)
                }
            }
        }, 0, 1, TimeUnit.SECONDS)
    }

    private fun stopPolling() {
        generation++
        polling?.cancel(true)
        polling = null
    }

    private fun display(snapshot: Snapshot) {
        val summary = when {
            snapshot.error != null -> "Laptop scan error · ${snapshot.error}"
            snapshot.scannedAt == null -> "Waiting for the laptop's first scan…"
            snapshot.readings.isEmpty() -> "Waiting for two access points on the laptop…"
            else -> "Last laptop scan · ${DateFormat.getTimeInstance().format(Date(snapshot.scannedAt))}"
        }
        status.text = if (snapshot.demo) "Demo mode · $summary" else summary
        cards.forEachIndexed { index, card -> card.show(snapshot.readings.getOrNull(index)) }
    }

    private fun displayError(error: Throwable) {
        status.text = getString(R.string.connection_error, error.localizedMessage.orEmpty())
        cards.forEach { it.show(null) }
    }

    private inner class ReadingCard(number: Int) {
        val view = column().apply {
            background = GradientDrawable().apply {
                setColor(panelColor)
                cornerRadius = dp(16).toFloat()
            }
            setPadding(dp(16), dp(14), dp(16), dp(14))
            addView(label("Laptop → AP $number", 14, accentColor, bold = true))
        }
        private val name = label("No reading", 20, primaryColor, bold = true)
        private val detail = label("", 14, secondaryColor)
        private val distance = label("—", 28, primaryColor, bold = true)

        init {
            view.addView(name, row(top = 6))
            view.addView(detail, row(top = 4))
            view.addView(distance, row(top = 8))
        }

        fun show(reading: Reading?) {
            name.text = reading?.ssid ?: "No reading"
            detail.text = when {
                reading == null -> ""
                reading.rssi == null -> "${reading.bssid} · RSSI unavailable"
                else -> "${reading.bssid} · ${reading.rssi} dBm"
            }
            distance.text = when {
                reading?.meters == null -> "—"
                reading.meters < 0.01 -> "≈ <0.01 m"
                else -> String.format(Locale.getDefault(), "≈ %.2f m", reading.meters)
            }
        }
    }

    private fun dp(value: Int) = (value * resources.displayMetrics.density).roundToInt()

    private fun column() = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }

    private fun row(top: Int = 0) = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply {
        topMargin = dp(top)
    }

    private fun label(value: String, size: Int, color: Int, bold: Boolean = false) = TextView(this).apply {
        text = value
        textSize = size.toFloat()
        setTextColor(color)
        if (bold) setTypeface(typeface, Typeface.BOLD)
    }
}

private data class Reading(val ssid: String, val bssid: String, val rssi: Int?, val meters: Double?)

private data class Snapshot(
    val demo: Boolean,
    val scannedAt: Long?,
    val error: String?,
    val readings: List<Reading>,
)

private fun parseEndpoint(input: String): URL? = runCatching {
    val uri = URI(if (input.contains("://")) input else "http://$input")
    require(uri.scheme.equals("http", ignoreCase = true) && uri.host != null)
    require(uri.port == -1 || uri.port in 1..65535)
    require(uri.userInfo == null && uri.query == null && uri.fragment == null)
    require(uri.path == "" || uri.path == "/")
    URI("http", null, uri.host, if (uri.port == -1) 8765 else uri.port,
        "/api/readings", null, null).toURL()
}.getOrNull()

private fun fetch(url: URL): Snapshot {
    val connection = (url.openConnection() as HttpURLConnection).apply {
        connectTimeout = 2500
        readTimeout = 2500
        instanceFollowRedirects = false
        useCaches = false
    }
    try {
        val code = connection.responseCode
        if (code != HttpURLConnection.HTTP_OK) throw IOException("Laptop server returned HTTP $code.")
        val json = JSONObject(connection.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() })
        val selected = json.getJSONArray("selected")
        val readings = (0 until selected.length()).map { index ->
            val point = selected.getJSONObject(index)
            Reading(point.getString("ssid"), point.getString("bssid"),
                if (point.isNull("rssi_dbm")) null else point.getInt("rssi_dbm"),
                if (point.isNull("distance_m")) null else point.getDouble("distance_m"))
        }
        return Snapshot(json.getBoolean("demo"),
            if (json.isNull("scanned_at_ms")) null else json.getLong("scanned_at_ms"),
            if (json.isNull("error")) null else json.getString("error"), readings)
    } finally {
        connection.disconnect()
    }
}
