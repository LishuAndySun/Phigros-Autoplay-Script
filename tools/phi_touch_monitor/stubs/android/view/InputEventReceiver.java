package android.view;
public abstract class InputEventReceiver { public InputEventReceiver(InputChannel c, android.os.Looper l) {} public void onInputEvent(InputEvent e) {} public final void finishInputEvent(InputEvent e, boolean handled) {} public void dispose() {} }
