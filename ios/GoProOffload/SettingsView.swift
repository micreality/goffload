// SPDX-License-Identifier: MIT
// Copyright (c) 2026 micreality

import SwiftUI
import CoreBluetooth

/// Asks a nearby GoPro (in pairing mode) to switch its Wi-Fi on. Best effort.
final class GoProBLE: NSObject, ObservableObject, CBCentralManagerDelegate, CBPeripheralDelegate {
    @Published var status = ""
    private var central: CBCentralManager?
    private var camera: CBPeripheral?
    private let service = CBUUID(string: "FEA6")
    private let command = CBUUID(string: "B5F90072-AA8D-11E3-9046-0002A5D5C51B")

    func start() {
        status = "Looking for a camera…"
        if let c = central, c.state == .poweredOn { scan() } else if central == nil {
            central = CBCentralManager(delegate: self, queue: nil)
        }
    }

    private func scan() {
        central?.scanForPeripherals(withServices: [service])
    }

    func centralManagerDidUpdateState(_ central: CBCentralManager) {
        switch central.state {
        case .poweredOn: scan()
        case .unauthorized: status = "Bluetooth permission was denied. Turn it on in iOS Settings."
        case .poweredOff: status = "Bluetooth is off."
        default: break
        }
    }

    func centralManager(_ central: CBCentralManager, didDiscover peripheral: CBPeripheral,
                        advertisementData: [String: Any], rssi RSSI: NSNumber) {
        camera = peripheral
        peripheral.delegate = self
        central.stopScan()
        status = "Connecting to \(peripheral.name ?? "camera")…"
        central.connect(peripheral)
    }

    func centralManager(_ central: CBCentralManager, didConnect peripheral: CBPeripheral) {
        peripheral.discoverServices([service])
    }

    func peripheral(_ peripheral: CBPeripheral, didDiscoverServices error: Error?) {
        for s in peripheral.services ?? [] { peripheral.discoverCharacteristics([command], for: s) }
    }

    func peripheral(_ peripheral: CBPeripheral, didDiscoverCharacteristicsFor service: CBService, error: Error?) {
        guard let ch = service.characteristics?.first(where: { $0.uuid == command }) else { return }
        peripheral.writeValue(Data([0x03, 0x17, 0x01, 0x01]), for: ch, type: .withResponse)
    }

    func peripheral(_ peripheral: CBPeripheral, didWriteValueFor characteristic: CBCharacteristic, error: Error?) {
        if let error {
            status = "The camera said no: \(error.localizedDescription). Put it in pairing mode and try again."
        } else {
            status = "Wi-Fi is on. Join the camera's network in iOS Settings, then use Camera Wi-Fi in Import."
        }
        central?.cancelPeripheralConnection(peripheral)
    }
}

struct SettingsView: View {
    @AppStorage(Pref.sort) private var sortRaw = SortMode.newest.rawValue
    @AppStorage(Pref.verify) private var verify = true
    @AppStorage(Pref.askAuth) private var askAuth = true
    @AppStorage(Pref.host) private var host = "10.5.5.9"
    @AppStorage(Pref.keepAwake) private var keepAwake = true
    @StateObject private var ble = GoProBLE()

    var body: some View {
        NavigationStack {
            Form {
                Section("Importing") {
                    Picker("Default sort", selection: $sortRaw) {
                        ForEach(SortMode.allCases) { Text($0.rawValue).tag($0.rawValue) }
                    }
                    Toggle("Check every copy", isOn: $verify)
                    Toggle("Keep screen on while importing", isOn: $keepAwake)
                    Text("Files only count as safe to clear from a card if the copy was checked.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                Section("Safety") {
                    Toggle("Face ID or passcode before deleting", isOn: $askAuth)
                    Text("Nothing is ever deleted automatically, and the app never deletes from a camera.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                Section("Camera") {
                    TextField("Camera address", text: $host)
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                    Button("Switch on camera Wi-Fi (Bluetooth)") { ble.start() }
                    if !ble.status.isEmpty { Text(ble.status).font(.footnote) }
                    Text("Put the camera in pairing mode first (Preferences, Connections, Connect Device, GoPro App). iOS can't join the camera's network for you, so join it in Settings, Wi-Fi.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                Section("Where files live") {
                    Text("Footage is saved in the Files app under On My iPhone, GoPro Offload.")
                        .font(.footnote)
                }
            }
            .navigationTitle("Settings")
        }
    }
}
