import type { PlatformAccessory, Service } from 'homebridge';
import type { ProLogicPlatform } from './platform';

/**
 * Contact sensor whose only job is to raise a HomeKit push notification when
 * the sidecar cannot reach the pad bridge.
 *
 * Why a sensor rather than reusing the Bridge Health switch: the Home app
 * offers notifications for sensors, locks, doors and windows, and NOT for
 * switches. The bridge-health tile was originally a ContactSensor and was
 * deliberately converted to a Switch so that tapping it runs a live probe —
 * a genuinely useful thing, but it silently gave up the ability to alert.
 * See the note in bridgeHealthAccessory.ts.
 *
 * Kept as a SEPARATE accessory on purpose, not a second service on the
 * existing one:
 *
 *  - The switch's meaning is backend-dependent (AquaConnect: "power-cycle the
 *    box"; pad bridge: "the pad is unreachable"). Those are different
 *    responses, and an alarm should mean one thing.
 *  - The switch is also a test button. An accessory whose job is to be a
 *    reliable alarm should not be something you can tap and change.
 *
 * State mapping — CONTACT_NOT_DETECTED ("open") is the alarm, because that is
 * what the Home app notifies on and phrases as "<Name> Opened". Inverting this
 * would produce a sensor that is silent exactly when it matters, which is the
 * worst failure this accessory could have, so it is asserted in one place and
 * derived nowhere else.
 *
 * Known limitation, stated where someone will find it: this only fires while
 * the hop, Homebridge and the sidecar are all alive. If one of THOSE is what
 * failed, the plugin simply stops updating and HomeKit shows the tile
 * unresponsive with no push — the 45-hour DNS outage had exactly that shape.
 * Covering it needs an external dead-man's switch; see docs/backlog.md.
 */
export class OfflineSensorAccessory {
  private readonly service: Service;
  private offline = false;

  constructor(
    private readonly platform: ProLogicPlatform,
    private readonly accessory: PlatformAccessory,
  ) {
    this.accessory.getService(this.platform.Service.AccessoryInformation)!
      .setCharacteristic(this.platform.Characteristic.Manufacturer, 'Hayward')
      .setCharacteristic(this.platform.Characteristic.Model, 'ProLogic/AquaPlus')
      .setCharacteristic(this.platform.Characteristic.SerialNumber, 'pad-health');

    this.service = this.accessory.getService(this.platform.Service.ContactSensor)
      ?? this.accessory.addService(this.platform.Service.ContactSensor);

    this.service.setCharacteristic(this.platform.Characteristic.Name, accessory.displayName);

    this.service.getCharacteristic(this.platform.Characteristic.ContactSensorState)
      .onGet(() => this.contactState());
  }

  /** The single place the alarm polarity is decided. */
  private contactState(): number {
    const C = this.platform.Characteristic.ContactSensorState;
    return this.offline ? C.CONTACT_NOT_DETECTED : C.CONTACT_DETECTED;
  }

  /**
   * `wedged` is /status['bridge_wedged'] — the sidecar's own judgement that the
   * bridge is unreachable, after its consecutive-miss debounce. Deliberately
   * the ONLY input: staleness and panel faults are different conditions with
   * different responses, and mixing them into one alarm makes it mean nothing.
   */
  updateOffline(wedged: boolean): void {
    if (this.offline === wedged) return;
    this.offline = wedged;
    this.platform.log.info(
      `Pad Health Notification: ${wedged ? 'OFFLINE — bridge unreachable' : 'back online'}`);
    this.service.updateCharacteristic(
      this.platform.Characteristic.ContactSensorState, this.contactState());
  }
}
