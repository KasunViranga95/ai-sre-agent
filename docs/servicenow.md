# ServiceNow

The agent can copy each problem to ServiceNow. Free developer instances are available at <https://developer.servicenow.com>.

| When | What happens in ServiceNow |
|---|---|
| A problem is confirmed | A problem record (PRB) and a linked incident (INC) with impact and urgency are created |
| Someone acknowledges the alert or starts the workaround | The incident moves to In Progress |
| Something happens | The timeline is added as work notes |
| An operator creates an incident in the console | It is copied too, with the impact and urgency they chose |
| Service is restored | The incident is resolved with a closing code and notes |
| After that | The problem gets the root cause, fix and workaround, with the RCA report attached as PDF |

If you have Event Management, the agent can also send an event when a problem starts and a clear event when it ends.
ServiceNow turns these into alerts.

The problem record stays open on purpose: a person must finish the corrective actions and close it.

ServiceNow gets a new alert first, and then the agent shows it with its ServiceNow number. If ServiceNow does not answer within
10 seconds, the agent shows the alert anyway and sends it later, so a sleeping instance never hides an outage.

## Connect

1. In ServiceNow, create a user only for this agent. It needs to create and update incidents and problems and add attachments.
   The `itil` role covers incidents. Your administrator may need to add a problem management role.
2. On the server, run this. It asks for the address, user and password, tests them, and saves them only if they work:

   ```bash
   sudo /opt/sre-runner/connect-servicenow.sh
   ```

The login is kept in `/etc/sre-agent/servicenow.env`, readable by root only.

The **Incidents** page in the console then shows **Connected**. The ServiceNow numbers there and under **Tickets** open the matching record.
The public demo does not show them.

## Settings

Add these to `/etc/sre-agent/servicenow.env`, then run the script again or restart the console.

| Setting | Default | |
|---|---|---|
| `SERVICENOW_API_KEY` | | Use an inbound REST API key instead of a user and password |
| `SERVICENOW_CLOSE_CODE` | `Solution provided` | Must be a resolution code that exists in your instance |
| `SERVICENOW_ASSIGNMENT_GROUP` | | The `sys_id` of the group that gets the tickets |
| `SERVICENOW_EVENTS` | off | `1` sends events. Needs Event Management |

## Problems

| Message | What to do |
|---|---|
| Sign-in refused | Check the user and password. The user must be active |
| The user has no permission | Add the missing role |
| Not found, the instance may be asleep | Developer instances sleep when unused. Open yours in the browser to wake it |
| ServiceNow did not close the incident | Set `SERVICENOW_CLOSE_CODE` to a code from your instance. Some versions use `Solved (Permanently)` |

After an error the agent tries again, waiting up to 15 minutes. Incidents that ended before you connected are not copied.
