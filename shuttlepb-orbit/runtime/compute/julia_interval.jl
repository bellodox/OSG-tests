# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
# Operator-run JuliaIntervals candidate engine. Not a formal certificate checker.
using IntervalArithmetic
function q(s)
    length(s) <= 125 || error("rational too long")
    p = split(s, '/')
    length(p) == 2 || error("expected numerator/denominator")
    a, b = parse.(BigInt, p)
    b > 0 || error("positive denominator required")
    a // b
end
length(ARGS) in 4:36 || error("usage: julia_interval.jl lower upper parts coefficients...")
a, z = q(ARGS[1]), q(ARGS[2])
a <= z || error("invalid domain")
n = parse(Int, ARGS[3])
1 <= n <= 256 || error("invalid subdivision count")
c = q.(ARGS[4:end])
lo, hi = Inf, -Inf
for i in 0:n-1
    global lo, hi
    l = a + (z-a)*i/n
    h = a + (z-a)*(i+1)/n
    x = interval(Float64, l, h)
    r = interval(Float64, c[end])
    for j in length(c)-1:-1:1
        r = r*x + interval(Float64, c[j])
    end
    lo = min(lo, inf(r))
    hi = max(hi, sup(r))
end
isfinite(lo) && isfinite(hi) || error("nonfinite enclosure")
println(lo, " ", hi)
