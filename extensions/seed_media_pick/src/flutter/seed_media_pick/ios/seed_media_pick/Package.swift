// swift-tools-version: 5.9
// Swift Package Manager で組む時の形（CocoaPods で組む時は ../seed_media_pick.podspec）。
// 形は file_picker_darwin 2.4.2 の Package.swift に合わせた。

import PackageDescription

let package = Package(
    name: "seed_media_pick",
    platforms: [
        .iOS("14.0")
    ],
    products: [
        .library(name: "seed-media-pick", targets: ["seed_media_pick"])
    ],
    dependencies: [],
    targets: [
        .target(
            name: "seed_media_pick",
            dependencies: []
        )
    ]
)
