<#
.SYNOPSIS
  China Railway Fare & Reachability Offline Query Engine (Windows PowerShell 5.1 / C# fallback)
  Produces the exact same JSON schema as scripts/query_rail.py, with zero external dependencies.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts/query_rail.ps1 -Mode reach -From "上海" -MaxPrice 100 -MaxHours 2
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts/query_rail.ps1 -Mode plan -From "哈尔滨" -To "贵阳" -MaxTransfers 2 -AllowCityHop
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("reach", "plan", "reset-map")]
    [string]$Mode,

    [string]$From = "",
    [string]$To = "",
    [double]$MaxPrice = 0,
    [double]$MaxHours = 0,
    [int]$MaxTransfers = -1,
    [ValidateSet("all", "hsr", "emu", "hsr_emu", "conv")]
    [string]$TrainType = "all",
    [switch]$AllowCityHop,
    [switch]$IncludeNonOnline,
    [switch]$NoProbeTransfer,
    [switch]$SaveMap,
    [int]$Top = 6
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

if ($MaxTransfers -lt 0) {
    $MaxTransfers = if ($Mode -eq "plan") { 2 } else { 0 }
}

$baseDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)

if ($Mode -eq "reset-map") {
    $lqPath = Join-Path $baseDir "data\last-query.js"
    [System.IO.File]::WriteAllText($lqPath, "window.RAIL_LAST_QUERY = null;`n", (New-Object System.Text.UTF8Encoding($false)))
    $webUrl = "file:///" + (Join-Path $baseDir "web\index.html").Replace('\', '/')
    Write-Output ('{"mode":"reset-map","map_url":"' + $webUrl + '"}')
    exit 0
}

$csCode = @'
using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

public class ChinaRailEngine
{
    public class Station
    {
        public int Idx;
        public string Code, Name, Pinyin, City, Prov;
        public double Lat, Lng;
        public int OutTotal;
        public bool NonOnline;
    }

    public class ParetoTier
    {
        public int TimeMin;
        public double Price;
        public string Train;
    }

    public class EdgeOpt
    {
        public string Bucket, Label, Fastest;
        public int TimeMin, Cnt, Km;
        public double Price, MaxPrice, YwPrice;
        public bool Calibrated;
        public bool? SameTrainVerified;
    }

    public class RouteRec
    {
        public int ToIdx, Km;
        public bool Calibrated;
        public int HsrTime, HsrCnt, EmuTime, EmuCnt, ConvTime, ConvCnt;
        public double HsrMin, HsrMax, EmuMin, EmuMax, ConvMin, ConvYw;
        public string HsrFast, EmuFast, ConvFast;
        public List<ParetoTier> HsrPareto, EmuPareto, ConvPareto;
    }

    public class Endpoint
    {
        public string Type, Label, City;
        public List<int> Indices;
    }

    public class Leg
    {
        public int FromIdx, ToIdx, TimeMin, Km;
        public string From, To, Bucket, Label, Fastest;
        public double Price, MaxPrice, YwPrice;
        public bool Calibrated, CityHop;
        public bool? SameTrainVerified;
    }

    public class PlanState
    {
        public double Score1, Score2, TotalPrice;
        public int TotalTime, PenaltyMin, ConvTime, CityHops;
        public List<Leg> Legs;
    }

    private static readonly HashSet<string> Municipalities = new HashSet<string> { "北京", "上海", "天津", "重庆" };
    private static readonly HashSet<string> ExtraNonOnlineCodes = new HashSet<string> { "CIJ" };
    private const double MaxCityHopKm = 20.0;
    private const int SameStationTransferPenaltyMin = 35;
    private const int CityHopTransferPenaltyMin = 60;

    private static bool IsStationEnabled(Station st, bool includeNonOnline)
    {
        return includeNonOnline || !st.NonOnline;
    }

    private static double EvalPlanScore(double price, int timeMin, int transfers, int cityHops, int convTime, string obj)
    {
        if (obj == "time")
            return timeMin + transfers * 60.0 + cityHops * 50.0 + price * 0.08;
        if (obj == "balanced")
        {
            double effHours = (timeMin + transfers * 55.0 + cityHops * 55.0) / 60.0;
            double convFatigue = Math.Max(0.0, (convTime - 600.0) / 60.0) * 18.0;
            return price + 30.0 * effHours + transfers * 45.0 + cityHops * 35.0 + convFatigue;
        }
        return price + timeMin * 1e-5 + transfers * 1e-3;
    }

    private static double HaversineKm(double lat1, double lng1, double lat2, double lng2)
    {
        double r = 6371.0;
        double p1 = lat1 * Math.PI / 180.0, p2 = lat2 * Math.PI / 180.0;
        double dp = (lat2 - lat1) * Math.PI / 180.0, dl = (lng2 - lng1) * Math.PI / 180.0;
        double a = Math.Sin(dp / 2) * Math.Sin(dp / 2) + Math.Cos(p1) * Math.Cos(p2) * Math.Sin(dl / 2) * Math.Sin(dl / 2);
        return 2 * r * Math.Atan2(Math.Sqrt(a), Math.Sqrt(Math.Max(0.0, 1.0 - a)));
    }

    private static bool IsSameOriginArea(Endpoint origin, Station st)
    {
        if (origin.Type != "city") return false;
        if (st.City == origin.City) return true;
        if (Municipalities.Contains(origin.City) && st.Prov == origin.City) return true;
        return false;
    }

    private static List<int> NearbyCityStations(int u, List<Station> stations, Dictionary<string, List<int>> cityGroups, double maxKm, bool includeNonOnline)
    {
        var stU = stations[u];
        var res = new List<int> { u };
        foreach (int v in cityGroups[stU.City])
        {
            if (v == u) continue;
            var stV = stations[v];
            if (!IsStationEnabled(stV, includeNonOnline)) continue;
            if (HaversineKm(stU.Lat, stU.Lng, stV.Lat, stV.Lng) <= maxKm) res.Add(v);
        }
        return res;
    }

    private static string WriteLastQuery(string baseDir, object payload)
    {
        string outPath = Path.Combine(baseDir, "data", "last-query.js");
        string json = new JavaScriptSerializer().Serialize(payload);
        File.WriteAllText(outPath, "window.RAIL_LAST_QUERY = " + json + ";\n", new UTF8Encoding(false));
        return "file:///" + Path.Combine(baseDir, "web", "index.html").Replace('\\', '/');
    }

    private static string FmtTime(int min)
    {
        if (min < 60) return min + "分";
        int h = min / 60, m = min % 60;
        return m == 0 ? (h + "小时") : (h + "h" + m.ToString("D2") + "m");
    }

    private static object LoadJsArray(string path)
    {
        string txt = File.ReadAllText(path, Encoding.UTF8).Trim();
        int eq = txt.IndexOf('=');
        if (eq >= 0) txt = txt.Substring(eq + 1).Trim();
        if (txt.EndsWith(";")) txt = txt.Substring(0, txt.Length - 1).Trim();
        var ser = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
        return ser.DeserializeObject(txt);
    }

    private static int ToInt(object o) { return o == null ? 0 : Convert.ToInt32(o); }
    private static double ToDbl(object o) { return o == null ? 0.0 : Convert.ToDouble(o); }
    private static string ToStr(object o) { return o == null ? "" : o.ToString(); }

    private static List<ParetoTier> ParsePareto(Dictionary<string, object> dict, string key)
    {
        object raw;
        if (dict == null || !dict.TryGetValue(key, out raw) || raw == null) return null;
        var arr = raw as object[];
        if (arr == null || arr.Length == 0) return null;
        var list = new List<ParetoTier>(arr.Length);
        for (int i = 0; i < arr.Length; i++)
        {
            var pt = arr[i] as object[];
            if (pt == null || pt.Length < 2) continue;
            list.Add(new ParetoTier { TimeMin = ToInt(pt[0]), Price = ToDbl(pt[1]), Train = pt.Length > 2 ? ToStr(pt[2]) : "" });
        }
        return list.Count > 0 ? list : null;
    }

    private static void AddBucketOpts(List<EdgeOpt> list, List<ParetoTier> pareto, string bucket, string label, int timeMin, double minP, double maxP, double ywP, int cnt, string fast, int km, bool calibrated)
    {
        if (pareto != null && pareto.Count > 0)
        {
            foreach (var pt in pareto)
            {
                list.Add(new EdgeOpt
                {
                    Bucket = bucket, Label = label, TimeMin = pt.TimeMin, Price = pt.Price,
                    MaxPrice = maxP > 0 ? maxP : pt.Price, YwPrice = ywP, Cnt = cnt,
                    Fastest = string.IsNullOrEmpty(pt.Train) ? fast : pt.Train,
                    Km = km, Calibrated = calibrated, SameTrainVerified = true
                });
            }
        }
        else
        {
            list.Add(new EdgeOpt
            {
                Bucket = bucket, Label = label, TimeMin = timeMin, Price = minP,
                MaxPrice = maxP, YwPrice = ywP, Cnt = cnt, Fastest = fast,
                Km = km, Calibrated = calibrated, SameTrainVerified = cnt <= 1 ? (bool?)true : null
            });
        }
    }

    private static List<EdgeOpt> ExtractOpts(RouteRec r, string trainType)
    {
        var list = new List<EdgeOpt>(6);
        if ((trainType == "all" || trainType == "hsr" || trainType == "hsr_emu") && r.HsrCnt > 0 && r.HsrTime > 0 && r.HsrMin > 0)
            AddBucketOpts(list, r.HsrPareto, "hsr", "高铁/城际", r.HsrTime, r.HsrMin, r.HsrMax, 0, r.HsrCnt, r.HsrFast, r.Km, r.Calibrated);
        if ((trainType == "all" || trainType == "emu" || trainType == "hsr_emu") && r.EmuCnt > 0 && r.EmuTime > 0 && r.EmuMin > 0)
            AddBucketOpts(list, r.EmuPareto, "emu", "动集/市郊", r.EmuTime, r.EmuMin, r.EmuMax, 0, r.EmuCnt, r.EmuFast, r.Km, r.Calibrated);
        if ((trainType == "all" || trainType == "conv") && r.ConvCnt > 0 && r.ConvTime > 0 && r.ConvMin > 0)
            AddBucketOpts(list, r.ConvPareto, "conv", "普速", r.ConvTime, r.ConvMin, 0, r.ConvYw, r.ConvCnt, r.ConvFast, r.Km, r.Calibrated);
        return list;
    }

    private static EdgeOpt BestEdge(RouteRec r, string trainType, string obj)
    {
        var opts = ExtractOpts(r, trainType);
        if (opts.Count == 0) return null;
        EdgeOpt best = opts[0];
        double bestSc = EvalPlanScore(best.Price, best.TimeMin, 0, 0, best.Bucket == "conv" ? best.TimeMin : 0, obj);
        for (int i = 1; i < opts.Count; i++)
        {
            var c = opts[i];
            double sc = EvalPlanScore(c.Price, c.TimeMin, 0, 0, c.Bucket == "conv" ? c.TimeMin : 0, obj);
            bool better = (sc < bestSc) || (Math.Abs(sc - bestSc) < 1e-6 && c.Price < best.Price);
            if (better) { best = c; bestSc = sc; }
        }
        return best;
    }

    private static List<int> FilterCityIndices(List<int> idxs, List<Station> stations, bool includeNonOnline)
    {
        if (includeNonOnline) return new List<int>(idxs);
        var online = new List<int>(idxs.Count);
        foreach (int i in idxs) if (IsStationEnabled(stations[i], false)) online.Add(i);
        return online.Count > 0 ? online : new List<int>(idxs);
    }

    private static Endpoint ResolveEndpoint(string rawQuery, List<Station> stations, Dictionary<string, int> codeToIdx, Dictionary<string, int> nameToIdx, Dictionary<string, List<int>> cityGroups, bool includeNonOnline)
    {
        if (string.IsNullOrWhiteSpace(rawQuery)) return null;
        string raw = rawQuery.Trim();
        bool forceCity = raw.Contains("全市") || raw.EndsWith("市");
        string q = Regex.Replace(raw, "（全市）|\\(全市\\)|全市$", "").Trim();
        string qNoCity = (q.EndsWith("市") && q.Length > 1) ? q.Substring(0, q.Length - 1) : q;
        string qNoSt = (q.EndsWith("站") && q.Length > 1) ? q.Substring(0, q.Length - 1) : q;

        int idx;
        if (!forceCity)
        {
            if (codeToIdx.TryGetValue(q.ToUpperInvariant(), out idx))
                return new Endpoint { Type = "station", Label = stations[idx].Name, City = stations[idx].City, Indices = new List<int> { idx } };
            if (nameToIdx.TryGetValue(q, out idx))
            {
                if (!cityGroups.ContainsKey(q) || q.EndsWith("北") || q.EndsWith("南") || q.EndsWith("东") || q.EndsWith("西"))
                    return new Endpoint { Type = "station", Label = stations[idx].Name, City = stations[idx].City, Indices = new List<int> { idx } };
            }
            if (raw.EndsWith("站") && nameToIdx.TryGetValue(qNoSt, out idx))
                return new Endpoint { Type = "station", Label = stations[idx].Name, City = stations[idx].City, Indices = new List<int> { idx } };
        }
        List<int> cIdxs;
        if (cityGroups.TryGetValue(qNoCity, out cIdxs))
            return new Endpoint { Type = "city", Label = qNoCity + "（全市）", City = qNoCity, Indices = FilterCityIndices(cIdxs, stations, includeNonOnline) };
        if (nameToIdx.TryGetValue(qNoSt, out idx))
            return new Endpoint { Type = "station", Label = stations[idx].Name, City = stations[idx].City, Indices = new List<int> { idx } };
        foreach (var kv in cityGroups)
            if (kv.Key.Contains(qNoCity))
                return new Endpoint { Type = "city", Label = kv.Key + "（全市）", City = kv.Key, Indices = FilterCityIndices(kv.Value, stations, includeNonOnline) };
        foreach (var st in stations)
        {
            if (!IsStationEnabled(st, includeNonOnline)) continue;
            if (st.Name.Contains(qNoSt) || (!string.IsNullOrEmpty(st.Pinyin) && st.Pinyin == q.ToLowerInvariant()))
                return new Endpoint { Type = "station", Label = st.Name, City = st.City, Indices = new List<int> { st.Idx } };
        }
        return null;
    }

    private static Dictionary<string, object> LegToDict(Leg lg)
    {
        return new Dictionary<string, object>
        {
            { "from", lg.From }, { "to", lg.To }, { "label", lg.Label },
            { "price", lg.Price }, { "max_price", lg.MaxPrice }, { "yw_price", lg.YwPrice },
            { "time_min", lg.TimeMin }, { "time", FmtTime(lg.TimeMin) },
            { "km", lg.Km }, { "fastest", lg.Fastest },
            { "calibrated", lg.Calibrated }, { "same_train_verified", lg.SameTrainVerified },
            { "city_hop", lg.CityHop }
        };
    }

    private static Dictionary<int, Dictionary<string, object>> RunLayeredPlan(
        HashSet<int> originSet, HashSet<int> destSet, List<RouteRec>[] routes, List<Station> stations,
        Dictionary<string, List<int>> cityGroups, int maxTransfers, string trainType, bool allowCityHop, string obj, bool includeNonOnline)
    {
        var layer = new Dictionary<int, PlanState>();
        foreach (int idx in originSet)
            layer[idx] = new PlanState { Score1 = 0, Score2 = 0, TotalPrice = 0, TotalTime = 0, ConvTime = 0, CityHops = 0, Legs = new List<Leg>() };

        var bestByHop = new Dictionary<int, Dictionary<string, object>>();

        for (int hop = 1; hop <= maxTransfers + 1; hop++)
        {
            var nextLayer = new Dictionary<int, PlanState>();
            foreach (var kv in layer)
            {
                int u = kv.Key;
                var st0 = kv.Value;
                List<int> expandNodes = (hop >= 2 && allowCityHop) ? NearbyCityStations(u, stations, cityGroups, MaxCityHopKm, includeNonOnline) : new List<int> { u };

                foreach (int eu in expandNodes)
                {
                    bool isCityHop = eu != u;
                    int stepPenalty = (hop >= 2) ? (isCityHop ? CityHopTransferPenaltyMin : SameStationTransferPenaltyMin) : 0;
                    int nhops = st0.CityHops + (isCityHop ? 1 : 0);
                    var edges = routes[eu];
                    for (int i = 0; i < edges.Count; i++)
                    {
                        var r = edges[i];
                        int v = r.ToIdx;
                        if (originSet.Contains(v)) continue;
                        if (!destSet.Contains(v) && !IsStationEnabled(stations[v], includeNonOnline)) continue;
                        bool visited = false;
                        for (int k = 0; k < st0.Legs.Count; k++)
                            if (st0.Legs[k].FromIdx == v || st0.Legs[k].ToIdx == v) { visited = true; break; }
                        if (visited) continue;

                        List<EdgeOpt> opts;
                        if (obj == "price")
                        {
                            var be = BestEdge(r, trainType, "price");
                            if (be == null) continue;
                            opts = new List<EdgeOpt>(1) { be };
                        }
                        else
                        {
                            opts = ExtractOpts(r, trainType);
                            if (opts.Count == 0) continue;
                        }

                        foreach (var e in opts)
                        {
                            double np = Math.Round(st0.TotalPrice + e.Price, 1);
                            int nt = st0.TotalTime + e.TimeMin;
                            int npen = st0.PenaltyMin + stepPenalty;
                            int nct = st0.ConvTime + (e.Bucket == "conv" ? e.TimeMin : 0);
                            double s1 = EvalPlanScore(np, nt, hop - 1, nhops, nct, obj);
                            double s2 = (obj == "time") ? np : nt;

                            PlanState prev;
                            if (!nextLayer.TryGetValue(v, out prev) || s1 < prev.Score1 || (Math.Abs(s1 - prev.Score1) < 1e-6 && s2 < prev.Score2))
                            {
                                var legs = new List<Leg>(st0.Legs.Count + 1);
                                legs.AddRange(st0.Legs);
                                legs.Add(new Leg
                                {
                                    FromIdx = eu, ToIdx = v, From = stations[eu].Name, To = stations[v].Name,
                                    Bucket = e.Bucket, Label = e.Label, Price = e.Price, MaxPrice = e.MaxPrice, YwPrice = e.YwPrice,
                                    TimeMin = e.TimeMin, Km = e.Km, Fastest = e.Fastest, Calibrated = e.Calibrated,
                                    SameTrainVerified = e.SameTrainVerified, CityHop = isCityHop
                                });
                                nextLayer[v] = new PlanState { Score1 = s1, Score2 = s2, TotalPrice = np, TotalTime = nt, PenaltyMin = npen, ConvTime = nct, CityHops = nhops, Legs = legs };
                            }
                        }
                    }
                }
            }

            PlanState bestDest = null;
            foreach (int d in destSet)
            {
                PlanState cand;
                if (nextLayer.TryGetValue(d, out cand))
                {
                    if (bestDest == null || cand.Score1 < bestDest.Score1 || (Math.Abs(cand.Score1 - bestDest.Score1) < 1e-6 && cand.Score2 < bestDest.Score2))
                        bestDest = cand;
                }
            }
            if (bestDest != null)
            {
                int totalKm = 0;
                var legDicts = new List<object>();
                bool allVerified = true;
                foreach (var lg in bestDest.Legs)
                {
                    totalKm += lg.Km;
                    if (lg.SameTrainVerified != true) allVerified = false;
                    legDicts.Add(LegToDict(lg));
                }
                int effT = bestDest.TotalTime + bestDest.PenaltyMin;
                bestByHop[hop] = new Dictionary<string, object>
                {
                    { "transfers", hop - 1 },
                    { "total_price", bestDest.TotalPrice },
                    { "total_time_min", bestDest.TotalTime },
                    { "total_time", FmtTime(bestDest.TotalTime) },
                    { "transfer_penalty_min", bestDest.PenaltyMin },
                    { "effective_time_min", effT },
                    { "effective_time", FmtTime(effT) },
                    { "total_km", totalKm },
                    { "conv_time_min", bestDest.ConvTime },
                    { "city_hops", bestDest.CityHops },
                    { "same_train_verified", allVerified ? (bool?)true : null },
                    { "legs", legDicts }
                };
            }
            foreach (int d in destSet) nextLayer.Remove(d);
            layer = nextLayer;
        }
        return bestByHop;
    }

    public static string Execute(string baseDir, string mode, string fromLoc, string toLoc, double maxPrice, double maxHours, int maxTransfers, string trainType, bool allowCityHop, bool includeNonOnline, bool probeTransfer, bool saveMap, int top)
    {
        var ser = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
        string dataDir = Path.Combine(baseDir, "data");
        var rawSt = (object[])LoadJsArray(Path.Combine(dataDir, "china-stations.js"));
        var rawRt = (object[])LoadJsArray(Path.Combine(dataDir, "china-routes.js"));

        var stations = new List<Station>(rawSt.Length);
        var codeToIdx = new Dictionary<string, int>();
        var nameToIdx = new Dictionary<string, int>();
        var cityGroups = new Dictionary<string, List<int>>();

        for (int i = 0; i < rawSt.Length; i++)
        {
            var a = (object[])rawSt[i];
            string city = ToStr(a[3]);
            string name = ToStr(a[1]);
            if (string.IsNullOrEmpty(city)) city = name;
            string code = ToStr(a[0]);
            string pinyin = ToStr(a[2]).ToLowerInvariant();
            var st = new Station
            {
                Idx = i, Code = code, Name = name, Pinyin = pinyin,
                City = city, Prov = ToStr(a[4]), Lat = ToDbl(a[5]), Lng = ToDbl(a[6]), OutTotal = ToInt(a[7]),
                NonOnline = string.IsNullOrWhiteSpace(pinyin) || ExtraNonOnlineCodes.Contains(code.ToUpperInvariant())
            };
            stations.Add(st);
            codeToIdx[st.Code.ToUpperInvariant()] = i;
            if (!nameToIdx.ContainsKey(st.Name)) nameToIdx[st.Name] = i;
            List<int> grp;
            if (!cityGroups.TryGetValue(st.City, out grp)) { grp = new List<int>(); cityGroups[st.City] = grp; }
            grp.Add(i);
        }

        var routes = new List<RouteRec>[rawRt.Length];
        for (int i = 0; i < rawRt.Length; i++)
        {
            var arr = (object[])rawRt[i];
            var list = new List<RouteRec>(arr.Length);
            for (int j = 0; j < arr.Length; j++)
            {
                var r = (object[])arr[j];
                var pDict = (r.Length > 19) ? (r[19] as Dictionary<string, object>) : null;
                list.Add(new RouteRec
                {
                    ToIdx = ToInt(r[0]), Km = ToInt(r[1]), Calibrated = ToInt(r[2]) == 1,
                    HsrTime = ToInt(r[3]), HsrMin = ToDbl(r[4]), HsrMax = ToDbl(r[5]), HsrCnt = ToInt(r[6]), HsrFast = ToStr(r[7]),
                    EmuTime = ToInt(r[8]), EmuMin = ToDbl(r[9]), EmuMax = ToDbl(r[10]), EmuCnt = ToInt(r[11]), EmuFast = ToStr(r[12]),
                    ConvTime = ToInt(r[13]), ConvMin = ToDbl(r[14]), ConvYw = ToDbl(r[15]), ConvCnt = ToInt(r[16]), ConvFast = ToStr(r[17]),
                    HsrPareto = ParsePareto(pDict, "h"), EmuPareto = ParsePareto(pDict, "e"), ConvPareto = ParsePareto(pDict, "c")
                });
            }
            routes[i] = list;
        }

        string webPath = "file:///" + Path.Combine(baseDir, "web", "index.html").Replace('\\', '/');

        if (mode == "plan")
        {
            var origin = ResolveEndpoint(fromLoc, stations, codeToIdx, nameToIdx, cityGroups, includeNonOnline);
            var dest = ResolveEndpoint(toLoc, stations, codeToIdx, nameToIdx, cityGroups, includeNonOnline);
            if (origin == null) return ser.Serialize(new Dictionary<string, object> { { "error", "未找到出发地: " + fromLoc } });
            if (dest == null) return ser.Serialize(new Dictionary<string, object> { { "error", "未找到目的地: " + toLoc } });

            var originSet = new HashSet<int>(origin.Indices);
            var destSet = new HashSet<int>(dest.Indices);
            int mt = Math.Max(0, Math.Min(10, maxTransfers));

            var directByBucket = new Dictionary<string, Dictionary<string, object>>();
            double? directMinPrice = null;
            foreach (int fIdx in origin.Indices)
            {
                foreach (var r in routes[fIdx])
                {
                    if (!destSet.Contains(r.ToIdx)) continue;
                    foreach (var o in ExtractOpts(r, trainType))
                    {
                        Dictionary<string, object> ex;
                        if (!directByBucket.TryGetValue(o.Bucket, out ex) || o.Price < (double)ex["price"] || (Math.Abs(o.Price - (double)ex["price"]) < 1e-6 && o.TimeMin < (int)ex["time_min"]))
                        {
                            directByBucket[o.Bucket] = new Dictionary<string, object>
                            {
                                { "from", stations[fIdx].Name }, { "to", stations[r.ToIdx].Name },
                                { "bucket", o.Bucket }, { "label", o.Label },
                                { "price", o.Price }, { "max_price", o.MaxPrice }, { "yw_price", o.YwPrice },
                                { "time_min", o.TimeMin }, { "time", FmtTime(o.TimeMin) },
                                { "km", o.Km }, { "fastest", o.Fastest }, { "cnt", o.Cnt },
                                { "calibrated", o.Calibrated }, { "same_train_verified", o.SameTrainVerified }
                            };
                        }
                        if (!directMinPrice.HasValue || o.Price < directMinPrice.Value) directMinPrice = o.Price;
                    }
                }
            }

            var cheapHops = RunLayeredPlan(originSet, destSet, routes, stations, cityGroups, mt, trainType, allowCityHop, "price", includeNonOnline);
            var fastHops = RunLayeredPlan(originSet, destSet, routes, stations, cityGroups, mt, trainType, allowCityHop, "time", includeNonOnline);
            var balHops = RunLayeredPlan(originSet, destSet, routes, stations, cityGroups, mt, trainType, allowCityHop, "balanced", includeNonOnline);

            var recommended = new List<object>();
            var seen = new HashSet<string>();

            Action<string, Dictionary<string, object>> addPlan = (tag, p) =>
            {
                if (p == null) return;
                string sig = ser.Serialize(p["legs"]);
                if (!seen.Add(sig)) return;
                var copy = new Dictionary<string, object>(p);
                copy["tag"] = tag;
                int tr = (int)p["transfers"];
                double tp = (double)p["total_price"];
                if (directMinPrice.HasValue && tr > 0 && tp < directMinPrice.Value)
                    copy["savings_vs_direct"] = Math.Round(directMinPrice.Value - tp, 1);
                recommended.Add(copy);
            };

            var allBal = balHops.Values.OrderBy(x => EvalPlanScore((double)x["total_price"], (int)x["total_time_min"], (int)x["transfers"], (int)x["city_hops"], (int)x["conv_time_min"], "balanced")).ToList();
            if (allBal.Count > 0) addPlan("推荐路线", allBal[0]);
            if (cheapHops.ContainsKey(1)) addPlan("直达最便宜", cheapHops[1]);
            if (fastHops.ContainsKey(1)) addPlan("直达最快", fastHops[1]);
            var allCheap = cheapHops.Values.OrderBy(x => (double)x["total_price"]).ThenBy(x => (int)x["effective_time_min"]).ToList();
            if (allCheap.Count > 0) addPlan("价格最低", allCheap[0]);
            var allFast = fastHops.Values.OrderBy(x => EvalPlanScore((double)x["total_price"], (int)x["total_time_min"], (int)x["transfers"], (int)x["city_hops"], (int)x["conv_time_min"], "time")).ToList();
            if (allFast.Count > 0) addPlan("耗时最短", allFast[0]);
            foreach (int h in cheapHops.Keys.OrderBy(x => x))
            {
                if (recommended.Count >= top) break;
                addPlan(h > 1 ? ((h - 1) + "次中转最低价") : "直达方案", cheapHops[h]);
            }

            var resObj = new Dictionary<string, object>
            {
                { "mode", "plan" },
                { "query", new Dictionary<string, object> { { "from", origin.Label }, { "to", dest.Label }, { "max_transfers", mt }, { "train_type", trainType }, { "allow_city_hop", allowCityHop } } },
                { "direct_options", directByBucket.Values.ToList() },
                { "recommended_plans", recommended }
            };
            if (saveMap)
            {
                resObj["map_url"] = WriteLastQuery(baseDir, new Dictionary<string, object>
                {
                    { "mode", "plan" }, { "from", origin.Label }, { "to", dest.Label },
                    { "maxT", mt }, { "type", trainType }, { "cityHop", allowCityHop ? 1 : 0 }
                });
            }
            return ser.Serialize(resObj);
        }
        else
        {
            var origin = ResolveEndpoint(fromLoc, stations, codeToIdx, nameToIdx, cityGroups, includeNonOnline);
            if (origin == null) return ser.Serialize(new Dictionary<string, object> { { "error", "未找到出发地: " + fromLoc } });

            var originSet = new HashSet<int>(origin.Indices);
            int? maxTime = maxHours > 0 ? (int?)((int)Math.Round(maxHours * 60)) : null;
            double? maxP = maxPrice > 0 ? (double?)maxPrice : null;
            int mt = Math.Max(0, Math.Min(10, maxTransfers));

            var directBest = new Dictionary<int, Dictionary<string, object>>();
            var directBuckets = new Dictionary<int, Dictionary<string, Dictionary<string, object>>>();

            foreach (int fIdx in origin.Indices)
            {
                foreach (var r in routes[fIdx])
                {
                    int toIdx = r.ToIdx;
                    if (originSet.Contains(toIdx)) continue;
                    if (!IsStationEnabled(stations[toIdx], includeNonOnline)) continue;
                    if (IsSameOriginArea(origin, stations[toIdx])) continue;
                    var opts = ExtractOpts(r, trainType);
                    foreach (var o in opts)
                    {
                        if (maxTime.HasValue && o.TimeMin > maxTime.Value) continue;
                        if (maxP.HasValue && o.Price > maxP.Value) continue;

                        bool isCombo = maxTime.HasValue && maxP.HasValue;
                        bool unverifiedCombo = isCombo && o.SameTrainVerified != true;
                        Dictionary<string, object> cur;
                        if (!directBest.TryGetValue(toIdx, out cur))
                        {
                            cur = new Dictionary<string, object>
                            {
                                { "station", stations[toIdx].Name }, { "city", stations[toIdx].City }, { "prov", stations[toIdx].Prov },
                                { "km", r.Km }, { "calibrated", r.Calibrated },
                                { "min_price", o.Price }, { "min_time_min", o.TimeMin }, { "min_time", FmtTime(o.TimeMin) },
                                { "from_station", stations[fIdx].Name }, { "mode", "direct" },
                                { "same_train_verified", o.SameTrainVerified },
                                { "unverified_combo", unverifiedCombo }
                            };
                            directBest[toIdx] = cur;
                            directBuckets[toIdx] = new Dictionary<string, Dictionary<string, object>>();
                        }
                        else
                        {
                            if (o.Price < (double)cur["min_price"] || (Math.Abs(o.Price - (double)cur["min_price"]) < 1e-6 && o.TimeMin < (int)cur["min_time_min"]))
                            {
                                cur["min_price"] = o.Price;
                                cur["from_station"] = stations[fIdx].Name;
                            }
                            if (o.TimeMin < (int)cur["min_time_min"])
                            {
                                cur["min_time_min"] = o.TimeMin;
                                cur["min_time"] = FmtTime(o.TimeMin);
                            }
                            if (r.Calibrated) cur["calibrated"] = true;
                            if (o.SameTrainVerified == true) cur["same_train_verified"] = true;
                            if (!unverifiedCombo) cur["unverified_combo"] = false;
                        }

                        var bMap = directBuckets[toIdx];
                        Dictionary<string, object> exB;
                        if (!bMap.TryGetValue(o.Bucket, out exB) || o.Price < (double)exB["price"] || (Math.Abs(o.Price - (double)exB["price"]) < 1e-6 && o.TimeMin < (int)exB["time_min"]))
                        {
                            bMap[o.Bucket] = new Dictionary<string, object>
                            {
                                { "bucket", o.Bucket }, { "label", o.Label }, { "price", o.Price },
                                { "time_min", o.TimeMin }, { "time", FmtTime(o.TimeMin) },
                                { "from_station", stations[fIdx].Name }, { "fastest", o.Fastest },
                                { "same_train_verified", o.SameTrainVerified }
                            };
                        }
                    }
                }
            }

            foreach (var kv in directBest)
                kv.Value["options"] = directBuckets[kv.Key].Values.OrderBy(x => (double)x["price"]).ToList();

            // Probe 1-transfer or multi-transfer
            int probeT = probeTransfer ? Math.Max(mt, 1) : mt;
            var transferBest = new Dictionary<int, Dictionary<string, object>>();
            if (probeT > 0)
            {
                var cheapLayer = new Dictionary<int, PlanState>();
                var fastLayer = new Dictionary<int, PlanState>();
                foreach (int idx in origin.Indices)
                {
                    var init = new PlanState { TotalPrice = 0, TotalTime = 0, Legs = new List<Leg>() };
                    cheapLayer[idx] = init;
                    fastLayer[idx] = init;
                }

                for (int hop = 1; hop <= probeT + 1; hop++)
                {
                    var nextCheap = new Dictionary<int, PlanState>();
                    var nextFast = new Dictionary<int, PlanState>();
                    var sources = new HashSet<int>(cheapLayer.Keys);
                    foreach (int k in fastLayer.Keys) sources.Add(k);

                    foreach (int u in sources)
                    {
                        var statesU = new List<PlanState>(2);
                        PlanState sc, sf;
                        if (cheapLayer.TryGetValue(u, out sc)) statesU.Add(sc);
                        if (fastLayer.TryGetValue(u, out sf) && sf != sc) statesU.Add(sf);

                        List<int> expandNodes = (hop >= 2 && allowCityHop) ? NearbyCityStations(u, stations, cityGroups, MaxCityHopKm, includeNonOnline) : new List<int> { u };
                        foreach (int eu in expandNodes)
                        {
                            bool isCityHop = eu != u;
                            int stepPenalty = (hop >= 2) ? (isCityHop ? CityHopTransferPenaltyMin : SameStationTransferPenaltyMin) : 0;
                            foreach (var r in routes[eu])
                            {
                                int v = r.ToIdx;
                                if (originSet.Contains(v)) continue;
                                if (!IsStationEnabled(stations[v], includeNonOnline)) continue;
                                if (IsSameOriginArea(origin, stations[v])) continue;
                                var eC = BestEdge(r, trainType, "price");
                                if (eC == null) continue;
                                var eF = BestEdge(r, trainType, "time");
                                var cands = (eF != null && eF.Bucket != eC.Bucket) ? new[] { eC, eF } : new[] { eC };

                                foreach (var st0 in statesU)
                                {
                                    bool visited = false;
                                    for (int k = 0; k < st0.Legs.Count; k++)
                                        if (st0.Legs[k].FromIdx == v || st0.Legs[k].ToIdx == v) { visited = true; break; }
                                    if (visited) continue;

                                    foreach (var e in cands)
                                    {
                                        double np = Math.Round(st0.TotalPrice + e.Price, 1);
                                        int nt = st0.TotalTime + e.TimeMin;
                                        int npen = st0.PenaltyMin + stepPenalty;
                                        int effT = nt + npen;
                                        if (maxP.HasValue && np > maxP.Value) continue;
                                        if (maxTime.HasValue && effT > maxTime.Value) continue;

                                        PlanState prevC;
                                        bool beatC = !nextCheap.TryGetValue(v, out prevC) || np < prevC.TotalPrice || (Math.Abs(np - prevC.TotalPrice) < 1e-6 && effT < (prevC.TotalTime + prevC.PenaltyMin));
                                        PlanState prevF;
                                        bool beatF = !nextFast.TryGetValue(v, out prevF) || effT < (prevF.TotalTime + prevF.PenaltyMin) || (effT == (prevF.TotalTime + prevF.PenaltyMin) && np < prevF.TotalPrice);
                                        if (!beatC && !beatF) continue;

                                        var legs = new List<Leg>(st0.Legs.Count + 1);
                                        legs.AddRange(st0.Legs);
                                        legs.Add(new Leg
                                        {
                                            FromIdx = eu, ToIdx = v, From = stations[eu].Name, To = stations[v].Name,
                                            Bucket = e.Bucket, Label = e.Label, Price = e.Price, YwPrice = e.YwPrice,
                                            TimeMin = e.TimeMin, Km = e.Km, Fastest = e.Fastest, Calibrated = e.Calibrated,
                                            CityHop = isCityHop
                                        });
                                        var ns = new PlanState { TotalPrice = np, TotalTime = nt, PenaltyMin = npen, Legs = legs };
                                        if (beatC) nextCheap[v] = ns;
                                        if (beatF) nextFast[v] = ns;
                                    }
                                }
                            }
                        }
                    }

                    if (hop >= 2)
                    {
                        foreach (var kv in nextCheap)
                        {
                            int v = kv.Key;
                            var ns = kv.Value;
                            int effT = ns.TotalTime + ns.PenaltyMin;
                            Dictionary<string, object> ex;
                            if (!transferBest.TryGetValue(v, out ex) || ns.TotalPrice < (double)ex["total_price"] || (Math.Abs(ns.TotalPrice - (double)ex["total_price"]) < 1e-6 && effT < (int)ex["effective_time_min"]))
                            {
                                var legDicts = ns.Legs.Select(LegToDict).Cast<object>().ToList();
                                transferBest[v] = new Dictionary<string, object>
                                {
                                    { "station", stations[v].Name }, { "city", stations[v].City }, { "prov", stations[v].Prov },
                                    { "transfers", hop - 1 }, { "total_price", ns.TotalPrice },
                                    { "total_time_min", ns.TotalTime }, { "total_time", FmtTime(ns.TotalTime) },
                                    { "transfer_penalty_min", ns.PenaltyMin },
                                    { "effective_time_min", effT }, { "effective_time", FmtTime(effT) },
                                    { "legs", legDicts }
                                };
                            }
                        }
                    }
                    cheapLayer = nextCheap;
                    fastLayer = nextFast;
                }
            }

            var combined = new Dictionary<int, Dictionary<string, object>>(directBest);
            if (mt > 0)
            {
                foreach (var kv in transferBest)
                {
                    if ((int)kv.Value["transfers"] <= mt && !combined.ContainsKey(kv.Key))
                    {
                        var legs = (List<object>)kv.Value["legs"];
                        var firstLeg = (Dictionary<string, object>)legs[0];
                        combined[kv.Key] = new Dictionary<string, object>
                        {
                            { "station", kv.Value["station"] }, { "city", kv.Value["city"] }, { "prov", kv.Value["prov"] },
                            { "from_station", firstLeg["from"] },
                            { "min_price", kv.Value["total_price"] }, { "min_time_min", kv.Value["total_time_min"] }, { "min_time", kv.Value["total_time"] },
                            { "mode", kv.Value["transfers"] + "次中转" }, { "transfer_plan", kv.Value }
                        };
                    }
                }
            }

            var bestByCity = new Dictionary<string, Dictionary<string, object>>();
            var provs = new Dictionary<string, HashSet<string>>();
            foreach (var item in combined.Values)
            {
                string c = (string)item["city"];
                string p = string.IsNullOrEmpty((string)item["prov"]) ? "其他" : (string)item["prov"];
                if (!provs.ContainsKey(p)) provs[p] = new HashSet<string>();
                provs[p].Add(c);

                Dictionary<string, object> ex;
                if (!bestByCity.TryGetValue(c, out ex) || (double)item["min_price"] < (double)ex["min_price"] || (Math.Abs((double)item["min_price"] - (double)ex["min_price"]) < 1e-6 && (int)item["min_time_min"] < (int)ex["min_time_min"]))
                    bestByCity[c] = item;
            }

            var provSummary = provs.OrderByDescending(kv => kv.Value.Count).Select(kv => new Dictionary<string, object>
            {
                { "prov", kv.Key }, { "city_count", kv.Value.Count }, { "cities", kv.Value.OrderBy(x => x).Take(12).ToList() }
            }).ToList();

            var bands = new Dictionary<string, List<Dictionary<string, object>>>
            {
                { "within_1h", new List<Dictionary<string, object>>() },
                { "1h_to_2h", new List<Dictionary<string, object>>() },
                { "2h_to_3h", new List<Dictionary<string, object>>() },
                { "over_3h", new List<Dictionary<string, object>>() }
            };
            foreach (var it in bestByCity.Values)
            {
                int t = (int)it["min_time_min"];
                if (t <= 60) bands["within_1h"].Add(it);
                else if (t <= 120) bands["1h_to_2h"].Add(it);
                else if (t <= 180) bands["2h_to_3h"].Add(it);
                else bands["over_3h"].Add(it);
            }
            var nonEmptyBands = new Dictionary<string, object>();
            foreach (var kv in bands)
                if (kv.Value.Count > 0)
                    nonEmptyBands[kv.Key] = kv.Value.OrderBy(x => (double)x["min_price"]).ThenBy(x => (int)x["min_time_min"]).Take(15).ToList();

            var gems = new List<object>();
            if (mt == 0 && transferBest.Count > 0)
            {
                var candGems = new List<Tuple<int, double, int, Dictionary<string, object>, string>>();
                foreach (var kv in transferBest)
                {
                    var tp = kv.Value;
                    if ((int)tp["transfers"] != 1) continue;
                    string city = (string)tp["city"];
                    Dictionary<string, object> dItem;
                    if (!directBest.TryGetValue(kv.Key, out dItem) && !bestByCity.ContainsKey(city))
                        candGems.Add(Tuple.Create(0, (double)tp["total_price"], (int)tp["total_time_min"], tp, "直达未入围，1转解锁"));
                    else if (dItem != null && (double)tp["total_price"] <= (double)dItem["min_price"] - 10)
                    {
                        double save = Math.Round((double)dItem["min_price"] - (double)tp["total_price"], 1);
                        candGems.Add(Tuple.Create(1, -save, (int)tp["total_time_min"], tp, "比直达省¥" + save));
                    }
                }
                var seenGemCity = new HashSet<string>();
                foreach (var g in candGems.OrderBy(x => x.Item1).ThenBy(x => x.Item2).ThenBy(x => x.Item3))
                {
                    string c = (string)g.Item4["city"];
                    if (!seenGemCity.Add(c)) continue;
                    gems.Add(new Dictionary<string, object>
                    {
                        { "city", c }, { "station", g.Item4["station"] }, { "prov", g.Item4["prov"] },
                        { "reason", g.Item5 }, { "total_price", g.Item4["total_price"] },
                        { "total_time", g.Item4["total_time"] }, { "legs", g.Item4["legs"] }
                    });
                    if (gems.Count >= 6) break;
                }
            }

            var resObj = new Dictionary<string, object>
            {
                { "mode", "reach" },
                { "query", new Dictionary<string, object> { { "from", origin.Label }, { "origin_station_count", origin.Indices.Count }, { "max_price", maxP }, { "max_hours", maxHours }, { "max_transfers", mt }, { "train_type", trainType }, { "allow_city_hop", allowCityHop } } },
                { "summary", new Dictionary<string, object> { { "reachable_stations", combined.Count }, { "reachable_cities", bestByCity.Count }, { "provinces", provSummary } } },
                { "by_time_band", nonEmptyBands },
                { "transfer_gems", gems }
            };
            if (saveMap)
            {
                resObj["map_url"] = WriteLastQuery(baseDir, new Dictionary<string, object>
                {
                    { "mode", "reach" }, { "from", origin.Label }, { "maxH", maxHours },
                    { "maxP", maxPrice }, { "maxT", mt }, { "type", trainType }, { "cityHop", allowCityHop ? 1 : 0 }
                });
            }
            return ser.Serialize(resObj);
        }
    }
}
'@

if (-not ("ChinaRailEngine" -as [type])) {
    Add-Type -TypeDefinition $csCode -ReferencedAssemblies "System.Web.Extensions"
}

$json = [ChinaRailEngine]::Execute(
    $baseDir,
    $Mode,
    $From,
    $To,
    $MaxPrice,
    $MaxHours,
    $MaxTransfers,
    $TrainType,
    [bool]$AllowCityHop,
    [bool]$IncludeNonOnline,
    (-not [bool]$NoProbeTransfer),
    [bool]$SaveMap,
    $Top
)
Write-Output $json
