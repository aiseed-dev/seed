import 'package:flet/flet.dart';
import 'package:flutter/services.dart';

/// Python の MediaPick と、端末の側（Kotlin と Swift の SeedMediaPickPlugin）を繋ぐ。
class MediaPickService extends FletService {
  MediaPickService({required super.control});

  static const _channel = MethodChannel("dev.aiseed.seed/media_pick");

  @override
  void init() {
    super.init();
    control.addInvokeMethodListener(_invokeMethod);
  }

  @override
  void dispose() {
    control.removeInvokeMethodListener(_invokeMethod);
    super.dispose();
  }

  Future<dynamic> _invokeMethod(String name, dynamic args) async {
    switch (name) {
      case "pick":
        final max = (args is Map ? args["max"] : null) ?? 6;
        final got = await _channel.invokeMethod<List<dynamic>>("pick", {"max": max});
        return (got ?? [])
            .whereType<Map>()
            .map((m) => {
                  "path": m["path"],
                  "kind": m["kind"],
                  "original": m["original"],
                })
            .toList();
      case "clear":
        await _channel.invokeMethod("clear");
        return null;
      default:
        throw Exception("Unknown SeedMediaPick method: $name");
    }
  }
}
