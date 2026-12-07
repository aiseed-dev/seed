// SPDX-License-Identifier: AGPL-3.0-or-later
//
// 写真ライブラリーから写真と動画を選び、アプリの一時の場所（tmp/seed-pick）に写して道を返す（iPhone）。
//
// - Apple の写真の選び手（PHPickerViewController。iOS 14 から）。写真の許し（NSPhotoLibraryUsageDescription）は要らない。
// - 写真は元の形で受ける。JPEG はバイトのまま写す。HEIC などは ImageIO で JPEG に直す
//   （CGImageDestinationAddImageFromSource は元の EXIF、GPS、向きを写したまま画だけを JPEG にする）。UIImage は通さない。
// - 動画はそのまま写す。
//
// 返す物は一つずつ ["path", "kind": "photo" | "video", "original": NSNull]（本人が選び手の「オプション」で
// 場所を外したかは、こちらからは分からない）。

import Flutter
import ImageIO
import PhotosUI
import UIKit
import UniformTypeIdentifiers

public class SeedMediaPickPlugin: NSObject, FlutterPlugin {
  private static let channelName = "dev.aiseed.seed/media_pick"
  private static let jpegQuality = 0.92
  private var pending: FlutterResult?

  public static func register(with registrar: FlutterPluginRegistrar) {
    let channel = FlutterMethodChannel(name: channelName, binaryMessenger: registrar.messenger())
    let instance = SeedMediaPickPlugin()
    registrar.addMethodCallDelegate(instance, channel: channel)
  }

  static func folder() -> URL {
    FileManager.default.temporaryDirectory.appendingPathComponent("seed-pick", isDirectory: true)
  }

  public func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
    switch call.method {
    case "pick":
      let args = call.arguments as? [String: Any]
      pick(limit: (args?["max"] as? Int) ?? 6, result: result)
    case "clear":
      try? FileManager.default.removeItem(at: Self.folder())
      result(nil)
    default:
      result(FlutterMethodNotImplemented)
    }
  }

  private func pick(limit: Int, result: @escaping FlutterResult) {
    if pending != nil {
      result(FlutterError(code: "busy", message: "a pick is already open", details: nil))
      return
    }
    guard let top = Self.topController() else {
      result(FlutterError(code: "no_view", message: "no view controller to show the picker", details: nil))
      return
    }
    var config = PHPickerConfiguration(photoLibrary: .shared())
    config.filter = .any(of: [.images, .videos])
    config.selectionLimit = Swift.max(1, limit)
    config.preferredAssetRepresentationMode = .current
    let picker = PHPickerViewController(configuration: config)
    picker.delegate = self
    pending = result
    top.present(picker, animated: true)
    // 下へ払って閉じた時も、待っている Python に空を返す（返さないと次に押した時 busy になる）
    picker.presentationController?.delegate = self
  }

  private static func topController() -> UIViewController? {
    let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
    let windows = scenes.flatMap { $0.windows }
    var top = (windows.first { $0.isKeyWindow } ?? windows.first)?.rootViewController
    while let shown = top?.presentedViewController {
      top = shown
    }
    return top
  }

  // ---------------------------------------------------------------- 写す

  /// 写真: 元の形の物（JPEG で無い形を先に。選び手は JPEG に直した物を先に並べる事がある）。
  static func imageType(_ provider: NSItemProvider) -> UTType? {
    let images = provider.registeredTypeIdentifiers.compactMap { UTType($0) }.filter { $0.conforms(to: .image) }
    return images.first { !$0.conforms(to: .jpeg) } ?? images.first
  }

  static func load(
    _ provider: NSItemProvider, index: Int, into dir: URL, done: @escaping ([String: Any]?) -> Void
  ) {
    // 並びの初めの写真か動画の形で決める（Live Photo は写真の形が先に在り、組の動画は形に出ない。
    // file_picker_darwin 2.4.2 の MediaRepresentation と同じ見方）
    let media = provider.registeredTypeIdentifiers.compactMap { UTType($0) }
      .filter { $0.conforms(to: .image) || $0.conforms(to: .movie) }
    if let movie = media.first, movie.conforms(to: .movie) {
      provider.loadFileRepresentation(forTypeIdentifier: movie.identifier) { url, _ in
        // url は、この中を出ると消される。ここで写す
        guard let url = url else { return done(nil) }
        let ext = url.pathExtension.isEmpty ? (movie.preferredFilenameExtension ?? "mov") : url.pathExtension
        let dest = dir.appendingPathComponent("\(UUID().uuidString)-\(index).\(ext.lowercased())")
        do {
          try FileManager.default.copyItem(at: url, to: dest)
          done(["path": dest.path, "kind": "video", "original": NSNull()])
        } catch {
          done(nil)
        }
      }
      return
    }
    guard let image = imageType(provider) else { return done(nil) }
    provider.loadFileRepresentation(forTypeIdentifier: image.identifier) { url, _ in
      guard let url = url else { return done(nil) }
      let stem = "\(UUID().uuidString)-\(index)"
      let fm = FileManager.default
      if image.conforms(to: .jpeg) {
        let dest = dir.appendingPathComponent("\(stem).jpg")
        do {
          try fm.copyItem(at: url, to: dest)
          done(["path": dest.path, "kind": "photo", "original": NSNull()])
        } catch {
          done(nil)
        }
        return
      }
      let jpeg = dir.appendingPathComponent("\(stem).jpg")
      if writeJPEG(from: url, to: jpeg) {
        return done(["path": jpeg.path, "kind": "photo", "original": NSNull()])
      }
      try? fm.removeItem(at: jpeg)
      // 直せなかった物は元の形のまま渡す（アプリの側が、入れられない訳を一行で言う）
      let ext = url.pathExtension.isEmpty ? (image.preferredFilenameExtension ?? "heic") : url.pathExtension
      let dest = dir.appendingPathComponent("\(stem).\(ext.lowercased())")
      do {
        try fm.copyItem(at: url, to: dest)
        done(["path": dest.path, "kind": "photo", "original": NSNull()])
      } catch {
        done(nil)
      }
    }
  }

  /// 元の一枚目の画を JPEG にして書く。元の EXIF、GPS、TIFF（向き）は CGImageDestinationAddImageFromSource が写す。
  static func writeJPEG(from src: URL, to dest: URL) -> Bool {
    guard let source = CGImageSourceCreateWithURL(src as CFURL, nil),
      CGImageSourceGetCount(source) > 0,
      let destination = CGImageDestinationCreateWithURL(
        dest as CFURL, UTType.jpeg.identifier as CFString, 1, nil)
    else {
      return false
    }
    let props = [kCGImageDestinationLossyCompressionQuality: jpegQuality] as CFDictionary
    CGImageDestinationAddImageFromSource(destination, source, 0, props)
    return CGImageDestinationFinalize(destination)
  }
}

extension SeedMediaPickPlugin: PHPickerViewControllerDelegate {
  public func picker(_ picker: PHPickerViewController, didFinishPicking results: [PHPickerResult]) {
    picker.dismiss(animated: true)
    guard let result = pending else { return }
    pending = nil
    if results.isEmpty {  // 何も選ばずに閉じた
      result([])
      return
    }
    let dir = Self.folder()
    try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    let group = DispatchGroup()
    let lock = NSLock()
    var items = [[String: Any]?](repeating: nil, count: results.count)
    for (i, r) in results.enumerated() {
      group.enter()
      Self.load(r.itemProvider, index: i, into: dir) { item in
        lock.lock()
        items[i] = item
        lock.unlock()
        group.leave()
      }
    }
    group.notify(queue: .main) {
      result(items.compactMap { $0 })  // 選んだ順
    }
  }
}

extension SeedMediaPickPlugin: UIAdaptivePresentationControllerDelegate {
  public func presentationControllerDidDismiss(_ presentationController: UIPresentationController) {
    guard let result = pending else { return }
    pending = nil
    result([])
  }
}
