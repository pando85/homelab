# Archived: AppDaemon `dhw_control`

Retired when the optimizer took over DHW (ADR-0012 in `pando85/home-energy-optimizer`).
The module and its tests are kept here, outside `apps/`, so AppDaemon does not load them,
the ConfigMap does not mount them and CI does not collect the tests.

`input_boolean.appdaemon_dhw_enable` stays: the optimizer's vacation DHW switch references it.

To bring the legacy controller back, **revert the switch commit**: it moves both files back under
`apps/`, restores the `dhw_control` block of `apps/apps.yaml`, and removes `dhw_control.mode: live`
from the optimizer's service config. Set `input_boolean.appdaemon_dhw_enable` to `on` first.
Do not copy files back by hand.
