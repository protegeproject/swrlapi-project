import java.util.prefs.Preferences;

/** Configures only the file-backed preferences root supplied by the test runner. */
public class PrepareGraphicalProfile {
  public static void main(String[] args) throws Exception {
    String expectedFactory = "java.util.prefs.FileSystemPreferencesFactory";
    if (!expectedFactory.equals(System.getProperty("java.util.prefs.PreferencesFactory"))
        || System.getProperty("java.util.prefs.userRoot") == null) {
      throw new IllegalStateException("Graphical verification requires an isolated preferences root");
    }
    Preferences updates = Preferences.userRoot().node(
        "/PROTEGE_PREFERENCES/application_preferences/org.protege.editor.core.update.PluginManager");
    updates.putBoolean("CheckForUpdates", false);
    updates.flush();
    System.out.println("Disabled startup update checks in the isolated graphical test profile");
  }
}
