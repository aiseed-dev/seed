# CocoaPods で組む時の形（Swift Package Manager で組む時は seed_media_pick/Package.swift）。
# iOS 14 からは file_picker_darwin 2.4.2 と同じ（アプリはもうそれを要る）。PHPicker と UTType も iOS 14 から。
Pod::Spec.new do |s|
  s.name             = 'seed_media_pick'
  s.version          = '0.1.0'
  s.summary          = 'Pick photos and videos from the photo library with their location and time (seed).'
  s.description      = 'Pick photos and videos from the photo library with their location and time (seed).'
  s.homepage         = 'https://aiseed.dev'
  s.license          = { :type => 'AGPL-3.0-or-later' }
  s.author           = 'seed'
  s.source           = { :path => '.' }
  s.source_files     = 'seed_media_pick/Sources/seed_media_pick/**/*.swift'
  s.dependency 'Flutter'
  s.ios.deployment_target = '14.0'
  s.frameworks = 'PhotosUI', 'ImageIO', 'UniformTypeIdentifiers'
  s.pod_target_xcconfig = { 'DEFINES_MODULE' => 'YES' }
  s.swift_version = '5.0'
end
