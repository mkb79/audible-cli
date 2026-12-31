package org.json;

/** Compile-time stand-in for the platform class; signatures mirror the Android API. */
public class JSONArray {
    public JSONArray() {}

    public JSONArray(String json) throws JSONException {}

    public int length() { return 0; }

    public JSONArray put(boolean value) { return this; }

    public JSONArray put(double value) throws JSONException { return this; }

    public JSONArray put(int value) { return this; }

    public JSONArray put(long value) { return this; }

    public JSONArray put(Object value) { return this; }

    public int getInt(int index) throws JSONException { return 0; }

    public long getLong(int index) throws JSONException { return 0L; }

    public String getString(int index) throws JSONException { return null; }

    public JSONArray getJSONArray(int index) throws JSONException { return null; }

    public JSONObject getJSONObject(int index) throws JSONException { return null; }

    public String toString() { return null; }
}
