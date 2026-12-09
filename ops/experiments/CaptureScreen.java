import java.awt.Rectangle;
import java.awt.Robot;
import java.awt.Toolkit;
import java.nio.file.Path;
import javax.imageio.ImageIO;

/** Captures the isolated graphical test display when verification fails. */
public class CaptureScreen {
  public static void main(String[] args) throws Exception {
    if (args.length != 1) throw new IllegalArgumentException("Expected screenshot output path");
    Rectangle screen = new Rectangle(Toolkit.getDefaultToolkit().getScreenSize());
    ImageIO.write(new Robot().createScreenCapture(screen), "png", Path.of(args[0]).toFile());
  }
}
