name: ${name}
%{ for i, v in items ~}
- ${i}: ${upper(v)}
%{ endfor ~}
count: ${length(items)}
