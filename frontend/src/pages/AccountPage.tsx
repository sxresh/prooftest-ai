import {DeviceProfile} from "../components/DeviceProfile";
import {useEffect,useState} from "react";
import {Link} from "react-router";
import {listAnalyses,type AnalysisHistoryResponse} from "../lib/api";
import {language} from "../lib/repairs";

export function AccountPage(){
 const [data,setData]=useState<AnalysisHistoryResponse|null>(null);
 const [failed,setFailed]=useState(false);
 useEffect(()=>{
   let active=true;
   listAnalyses(10).then(d=>{if(active)setData(d)}).catch(()=>{if(active)setFailed(true)});
   return ()=>{active=false}
 },[]);
 return <div className="settings-page">
  <header className="settings-heading"><p className="eyebrow">PERSONAL WORKSPACE</p><h1>My account</h1><p>Signed in with Google. Your saved reports belong to this account.</p></header>
  <DeviceProfile/>
  <section className="pt-review"><h2>Recent activity</h2>
  {!data?<p role="status">{failed?"Activity unavailable. Open History to retry.":"Loading your activity…"}</p>:data.items.length?<><p>Across your latest {data.items.length} analyses</p><div className="pt-stats">
   <div><strong>{data.items.reduce((n,a)=>n+a.finding_count,0)}</strong> Findings</div>
   <div><strong>{new Set(data.items.map(a=>language(a.filename))).size}</strong> Languages</div>
   <div><strong>{new Date(data.items[0].completed_at).toLocaleDateString()}</strong> Last analysis</div>
   </div><p>Latest report · <Link to={"/app/history/"+data.items[0].analysis_id}>{data.items[0].filename}</Link></p></>:<p>No saved analyses yet.</p>}
  <Link to="/app/history">View history and delete reports →</Link></section>
  <section className="pt-review"><h2>Session & privacy</h2><p>Sessions expire after 30 minutes without qualifying analysis activity, or 12 hours after login. Use Sign out on a shared device.</p><p>Completed results are available for 30 days. Source and proposed edits are temporary. Download your code before leaving the editor.</p>
  <Link to="/app/settings">Appearance and default language →</Link></section>
 </div>
}
