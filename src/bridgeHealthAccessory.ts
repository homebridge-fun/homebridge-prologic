import type { PlatformAccessory, Service } from 'homebridge';
import type { ProLogicPlatform } from './platform';

/**
 * Switch tile that surfaces the bridge command-path health AND doubles as a
 * manual "test the bridge now" button.
 * On (true)  = bridge unhealthy. Off (false) = command path OK.
 *
 * The MEANING of "on" is backend-dependent:
 *  - AquaConnect: the box's command path wedged and needs a physical power-cycle
 *    ("Bridge Needs Rebooting").
 *  - RS-485 pad bridge: the pad is briefly unreachable; it self-heals when it
 *    reconnects — no reboot, just check the pad's Wi-Fi ("Bridge Offline").
 *
 * Tapping it (either direction) runs a live command-path probe and snaps the
 * tile to the real result, so it works as a test button.
 */
export class BridgeHealthAccessory {
  private readonly service: Service;
  private wedged = false;
  private testing = false;
  private readonly isRs485: boolean;

  constructor(
    private readonly platform: ProLogicPlatform,
    private readonly accessory: PlatformAccessory,
    backend: string,
  ) {
    this.isRs485 = backend === 'rs485bridge';
    this.accessory.getService(this.platform.Service.AccessoryInformation)!
      .setCharacteristic(this.platform.Characteristic.Manufacturer, 'Hayward')
      .setCharacteristic(this.platform.Characteristic.Model,
        this.isRs485 ? 'RS-485 pad bridge' : 'AquaConnect')
      .setCharacteristic(this.platform.Characteristic.SerialNumber, 'bridge-health');

    // Self-heal: this accessory was originally a ContactSensor. If a cached
    // copy still carries that service, strip it so HomeKit presents the Switch.
    //
    // What that conversion cost, recorded because it is not obvious: the Home
    // app offers push notifications for SENSORS and not for switches, so as a
    // Switch this tile can never alert you. Gaining tap-to-test lost the
    // alarm. That is why OfflineSensorAccessory exists as a separate contact
    // sensor rather than being folded back in here -- it is not a duplicate of
    // this tile, and merging the two would silently remove the notification
    // again.
    const staleContact = this.accessory.getService(this.platform.Service.ContactSensor);
    if (staleContact) {
      this.accessory.removeService(staleContact);
    }

    this.service = this.accessory.getService(this.platform.Service.Switch)
      ?? this.accessory.addService(this.platform.Service.Switch);

    this.service.setCharacteristic(this.platform.Characteristic.Name, accessory.displayName);

    this.service.getCharacteristic(this.platform.Characteristic.On)
      .onGet(() => this.wedged)
      // Fire-and-forget: the bridge probe can take a few seconds; awaiting it in
      // onSet risks HomeKit's timeout. handleManualTest snaps the tile itself.
      .onSet(value => { void this.handleManualTest(Boolean(value)); });
  }

  /**
   * Tapping the tile runs a live bridge test. The requested on/off value is
   * irrelevant — we always probe and then force the tile to the true result.
   * A brief delay before the corrective update avoids HomeKit's "updating a
   * characteristic within its own set handler" warning.
   */
  private async handleManualTest(requested: boolean): Promise<void> {
    if (this.testing) return;
    this.testing = true;
    this.platform.log.info(
      `[BridgeHealth] Manual bridge test requested via switch (tapped ${requested ? 'on' : 'off'})…`,
    );
    try {
      const wedged = await this.platform.sidecar.testBridge();
      this.wedged = wedged;
      const bad = this.isRs485
        ? 'OFFLINE — pad unreachable (self-heals on reconnect; check pad Wi-Fi)'
        : 'WEDGED — power-cycle the box';
      this.platform.log.info(
        `[BridgeHealth] Manual test result: ${wedged ? bad : 'healthy'}.`,
      );
    } catch (err) {
      this.platform.log.warn(
        '[BridgeHealth] Manual bridge test failed (sidecar unreachable?):',
        (err as Error).message,
      );
    } finally {
      this.testing = false;
      // Snap the tile to the true state regardless of what the user tapped.
      setTimeout(
        () => this.service.updateCharacteristic(this.platform.Characteristic.On, this.wedged),
        200,
      );
    }
  }

  updateWedged(wedged: boolean): void {
    if (this.wedged === wedged) return;
    this.wedged = wedged;
    this.service.updateCharacteristic(this.platform.Characteristic.On, wedged);
    if (wedged) {
      this.platform.log.warn(this.isRs485
        ? '[BridgeHealth] RS-485 pad bridge offline — will self-heal when it reconnects (check pad Wi-Fi).'
        : '[BridgeHealth] AquaConnect command path wedged — power-cycle the box to restore control.');
    } else {
      this.platform.log.info(this.isRs485
        ? '[BridgeHealth] RS-485 pad bridge back online.'
        : '[BridgeHealth] AquaConnect command path recovered.');
    }
  }
}

