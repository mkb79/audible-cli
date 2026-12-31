package org.json;

import java.util.Map;

/** Compile-time stand-in for the platform class; signatures mirror the Android API. */
public class JSONObject {
    public static final Object NULL = new Object();

    public JSONObject() {}

    public JSONObject(String json) throws JSONException {}

    public JSONObject put(String name, boolean value) throws JSONException { return this; }

    public JSONObject put(String name, double value) throws JSONException { return this; }

    public JSONObject put(String name, int value) throws JSONException { return this; }

    public JSONObject put(String name, long value) throws JSONException { return this; }

    public JSONObject put(String name, Object value) throws JSONException { return this; }

    public boolean has(String name) { return false; }

    public boolean getBoolean(String name) throws JSONException { return false; }

    public boolean optBoolean(String name) { return false; }

    public boolean optBoolean(String name, boolean fallback) { return false; }

    public int getInt(String name) throws JSONException { return 0; }

    public int optInt(String name) { return 0; }

    public int optInt(String name, int fallback) { return 0; }

    public long getLong(String name) throws JSONException { return 0L; }

    public long optLong(String name) { return 0L; }

    public long optLong(String name, long fallback) { return 0L; }

    public String getString(String name) throws JSONException { return null; }

    public String optString(String name) { return null; }

    public String optString(String name, String fallback) { return null; }

    public JSONArray getJSONArray(String name) throws JSONException { return null; }

    public JSONObject getJSONObject(String name) throws JSONException { return null; }

    public String toString() { return null; }
}
