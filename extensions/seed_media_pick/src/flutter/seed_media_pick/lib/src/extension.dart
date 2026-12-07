import 'package:flet/flet.dart';

import 'media_pick.dart';

class Extension extends FletExtension {
  @override
  FletService? createService(Control control) {
    switch (control.type) {
      case "SeedMediaPick":
        return MediaPickService(control: control);
      default:
        return null;
    }
  }
}
