# SSH Integration - Practical Examples

This document provides real-world examples of using the SSH integration in Home Assistant automations.

## Windows Display Output Switching

Automatically switch a Windows PC's display output between monitor and TV using PsExec.

### Prerequisites

- Windows PC with [PsTools (PsExec)](https://learn.microsoft.com/en-us/sysinternals/downloads/psexec) installed
- SSH server running on Windows (OpenSSH Server)
- Home Assistant SSH integration configured

### PowerShell Scripts

Create these scripts on your Windows PC:

**switch_to_tv.ps1**:
```powershell
# Switch PC output to TV/External Display
# Auto-detects active session for reliability over SSH

# Get active console session
$quserOutput = quser 2>&1 | Out-String

# Extract session number
if ($quserOutput -match 'console\s+(\d+)\s+Active') {
    $activeSession = $Matches[1]
} else {
    $activeSession = "1"  # Fallback
}

Write-Output "Switching to TV using session: $activeSession"

# Run DisplaySwitch in detected session
& psexec64 \\BIGPC -accepteula -i $activeSession C:\Windows\System32\DisplaySwitch.exe /external | Out-Null

Write-Output "Display switch command completed"
exit 0
```

**switch_to_monitor.ps1**:
```powershell
# Switch PC output to Monitor/Internal Display

$quserOutput = quser 2>&1 | Out-String

if ($quserOutput -match 'console\s+(\d+)\s+Active') {
    $activeSession = $Matches[1]
} else {
    $activeSession = "1"
}

Write-Output "Switching to monitor using session: $activeSession"

& psexec64 \\BIGPC -accepteula -i $activeSession C:\Windows\System32\DisplaySwitch.exe /internal | Out-Null

Write-Output "Display switch command completed"
exit 0
```

### Home Assistant Configuration

**scripts.yaml**:
```yaml
switch_pc_to_tv:
  alias: Switch PC to TV
  sequence:
    - service: ssh.execute_command
      target:
        device_id: <your_device_id>
      data:
        command: 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "C:\path\to\switch_to_tv.ps1"'
        timeout: 30
      response_variable: result

    - service: system_log.write
      data:
        level: info
        message: "Display switch: {{ result.results[0].stdout | join(' ') }} (exit: {{ result.results[0].code }})"
  mode: single

switch_pc_to_monitor:
  alias: Switch PC to Monitor
  sequence:
    - service: ssh.execute_command
      target:
        device_id: <your_device_id>
      data:
        command: 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "C:\path\to\switch_to_monitor.ps1"'
        timeout: 30
      response_variable: result

    - service: system_log.write
      data:
        level: info
        message: "Display switch: {{ result.results[0].stdout | join(' ') }} (exit: {{ result.results[0].code }})"
  mode: single
```

**automations.yaml**:
```yaml
# Switch to TV when starting gaming
- alias: "PC Gaming Mode - Switch to TV"
  trigger:
    - platform: state
      entity_id: input_button.gaming_mode
  action:
    - service: button.press
      target:
        entity_id: button.pc_power  # Wake-on-LAN button

    # Wait for SSH to be ready
    - wait_for_trigger:
        - platform: state
          entity_id: binary_sensor.pc_ssh_status
          to: "on"
      timeout: "00:03:00"

    # Wait for Windows session to be active
    - delay:
        seconds: 15

    # Switch display output
    - service: script.switch_pc_to_tv
  mode: single

# Switch to monitor when ending gaming
- alias: "PC Work Mode - Switch to Monitor"
  trigger:
    - platform: state
      entity_id: input_button.work_mode
  action:
    - service: script.switch_pc_to_monitor
  mode: single
```

### Key Points

- **Session Detection**: The regex pattern `console\s+(\d+)\s+Active` reliably extracts the session ID even in non-interactive SSH sessions
- **Out-Null**: Using `| Out-Null` prevents hanging when capturing PsExec output over SSH
- **PowerShell Flags**: `-NoProfile -NonInteractive` are required for reliable SSH execution
- **Timeout**: 30 seconds allows PsExec to complete without timing out
- **Logging**: Using `system_log.write` helps troubleshoot issues

---

## Advanced Disk Space Monitoring with Alerts

Monitor disk usage and send notifications when thresholds are exceeded.

### Configuration

```yaml
# Sensor command in SSH integration
- command: df -h / | tail -1 | awk '{print $5}' | sed 's/%//'
  scan_interval: 300
  sensors:
    - type: number
      name: Root Disk Usage
      key: root_disk_pct
      unit_of_measurement: "%"
```

### Automation with Dynamic Threshold

```yaml
automation:
  - alias: "Disk Space Alert"
    trigger:
      - platform: state
        entity_id: sensor.root_disk_usage
    condition:
      - condition: template
        value_template: "{{ states('sensor.root_disk_usage') | int > 80 }}"
    action:
      # Get detailed disk info via execute_command
      - service: ssh.execute_command
        target:
          device_id: <device_id>
        data:
          command: "df -h / && du -sh /var/* | sort -h | tail -5"
        response_variable: disk_details

      # Send detailed alert
      - service: notify.mobile_app
        data:
          title: "⚠️ Disk Space Warning"
          message: >
            Disk usage at {{ states('sensor.root_disk_usage') }}%

            Details:
            {{ disk_details.results[0].stdout }}
```

---

## Conditional Service Restart Based on Status

Restart a service only if it's not running, avoiding unnecessary disruptions.

### Binary Sensor Command

```yaml
- command: systemctl is-active nginx
  scan_interval: 60
  sensors:
    - type: binary
      name: Nginx Running
      key: nginx_status
      payload_on: "active"
      payload_off: "inactive"
```

### Automation

```yaml
automation:
  - alias: "Ensure Nginx Running"
    trigger:
      - platform: state
        entity_id: binary_sensor.nginx_running
        to: "off"
        for: "00:01:00"  # Grace period
    action:
      # Attempt restart
      - service: ssh.execute_command
        target:
          device_id: <device_id>
        data:
          command: "sudo systemctl restart nginx"
        response_variable: restart_result

      # Log result
      - service: system_log.write
        data:
          level: warning
          message: "Nginx restart: {{ restart_result.results[0].stdout }} (code: {{ restart_result.results[0].code }})"

      # Alert if restart failed
      - if:
          - condition: template
            value_template: "{{ restart_result.results[0].code != 0 }}"
        then:
          - service: notify.mobile_app
            data:
              title: "❌ Service Restart Failed"
              message: "Nginx failed to restart. Check logs."
```

---

## Multi-Device Command Execution

Execute the same command across multiple devices and aggregate results.

### Automation

```yaml
automation:
  - alias: "Update All Servers"
    trigger:
      - platform: time
        at: "03:00:00"
    action:
      # Execute on device 1
      - service: ssh.execute_command
        target:
          device_id: device_1_id
        data:
          command: "apt update && apt list --upgradable | wc -l"
        response_variable: server1_updates

      # Execute on device 2
      - service: ssh.execute_command
        target:
          device_id: device_2_id
        data:
          command: "apt update && apt list --upgradable | wc -l"
        response_variable: server2_updates

      # Send summary
      - service: notify.mobile_app
        data:
          title: "Server Updates Available"
          message: >
            Server 1: {{ server1_updates.results[0].stdout }} updates
            Server 2: {{ server2_updates.results[0].stdout }} updates
```

---

## Troubleshooting Example

When commands don't work as expected, use this debugging pattern:

```yaml
script:
  test_ssh_command:
    alias: Test SSH Command
    sequence:
      # Execute test command
      - service: ssh.execute_command
        target:
          device_id: <device_id>
        data:
          command: "your-command-here"
        response_variable: debug_result

      # Log full response structure
      - service: system_log.write
        data:
          level: warning
          message: "Full response: {{ debug_result }}"

      # Log individual fields
      - service: system_log.write
        data:
          level: warning
          message: |
            Success: {{ debug_result.results[0].success }}
            Exit Code: {{ debug_result.results[0].code }}
            Stdout: {{ debug_result.results[0].stdout }}
            Stderr: {{ debug_result.results[0].stderr }}
```

Check **Settings > System > Logs** to see the complete response structure and identify issues.
