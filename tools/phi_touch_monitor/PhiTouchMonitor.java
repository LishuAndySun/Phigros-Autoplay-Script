import android.os.*;
import android.view.*;
import org.json.*;
import java.io.*;
import java.lang.reflect.*;

/** Root app_process monitor. Never pilfers pointers; acknowledges events unhandled. */
public final class PhiTouchMonitor {
    public static void main(String[] args) throws Exception {
        if (args.length < 1) throw new IllegalArgumentException("output.jsonl [displayId=0] [durationMs=60000]");
        int display = args.length > 1 ? Integer.parseInt(args[1]) : 0;
        long duration = args.length > 2 ? Long.parseLong(args[2]) : 60000;
        Looper.prepare();
        Object binder = Class.forName("android.os.ServiceManager").getMethod("getService", String.class).invoke(null, "input");
        Object manager = Class.forName("android.hardware.input.IInputManager$Stub").getMethod("asInterface", IBinder.class).invoke(null, binder);
        Object monitor = manager.getClass().getMethod("monitorGestureInput", IBinder.class, String.class, int.class).invoke(manager, new Binder(), "PhiTouchMonitor", display);
        InputChannel channel = (InputChannel) monitor.getClass().getMethod("getInputChannel").invoke(monitor);
        PrintWriter output = new PrintWriter(new BufferedWriter(new FileWriter(args[0], false)));
        InputEventReceiver receiver = new InputEventReceiver(channel, Looper.myLooper()) {
            @Override public void onInputEvent(InputEvent event) {
                try {
                    if (event instanceof MotionEvent) {
                        MotionEvent m = (MotionEvent) event;
                        JSONObject j = new JSONObject();
                        j.put("captureElapsedNs", SystemClock.elapsedRealtimeNanos());
                        j.put("eventTimeMs", m.getEventTime()); j.put("downTimeMs", m.getDownTime());
                        j.put("action", m.getAction()); j.put("actionMasked", m.getActionMasked());
                        j.put("actionIndex", m.getActionIndex()); j.put("actionName", MotionEvent.actionToString(m.getAction()));
                        j.put("deviceId", m.getDeviceId()); j.put("source", m.getSource()); j.put("displayId", display);
                        JSONArray pointers = new JSONArray();
                        for (int i=0; i<m.getPointerCount(); i++) {
                            JSONObject p = new JSONObject(); p.put("id",m.getPointerId(i)); p.put("x",m.getX(i)); p.put("y",m.getY(i));
                            p.put("pressure",m.getPressure(i)); p.put("toolType",m.getToolType(i)); pointers.put(p);
                        }
                        j.put("pointers", pointers);
                        JSONArray history = new JSONArray();
                        for(int h=0; h<m.getHistorySize(); h++) {
                            JSONObject sample = new JSONObject(); sample.put("eventTimeMs",m.getHistoricalEventTime(h));
                            JSONArray hp = new JSONArray();
                            for(int i=0;i<m.getPointerCount();i++) { JSONObject p=new JSONObject();p.put("id",m.getPointerId(i));p.put("x",m.getHistoricalX(i,h));p.put("y",m.getHistoricalY(i,h));p.put("pressure",m.getHistoricalPressure(i,h));hp.put(p); }
                            sample.put("pointers",hp);history.put(sample);
                        }
                        j.put("history",history); output.println(j); output.flush();
                        if(output.checkError()) throw new IOException("JSONL write failed");
                    }
                } catch(Exception e) { e.printStackTrace(System.err); Looper.myLooper().quitSafely(); }
                finally { finishInputEvent(event,false); }
            }
        };
        System.err.println("READY display="+display);
        if(duration>0) new Handler(Looper.myLooper()).postDelayed(() -> Looper.myLooper().quitSafely(),duration);
        try { Looper.loop(); } finally { receiver.dispose(); monitor.getClass().getMethod("dispose").invoke(monitor); output.close(); }
    }
}
