// pages/RobotTeachPage.jsx — Maintenance → Robot Teach Log (2026-12-12); the same view as Historical Data → Robot Teach Log.
import PageTopbar from "../components/PageTopbar";
import RobotTeachLog from "../components/RobotTeachLog";

export default function RobotTeachPage() {
  return (
    <div style={{ minHeight: "100vh", background: "#f8fafc", padding: 16, color: "#0f172a" }}>
      <PageTopbar leading="Robot Teach" accent="Log" />
      <div style={{ marginTop: 14 }}><RobotTeachLog /></div>
    </div>
  );
}
