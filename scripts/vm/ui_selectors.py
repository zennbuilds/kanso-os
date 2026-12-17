"""Resolve human-readable controls against a fresh Settings widget tree."""

def resolve(widgets, target):
    candidates = [w for w in widgets if w['mapped'] and w['type'] == target['type']]
    if 'text' in target:
        candidates = [w for w in candidates if w.get('text') == target['text']]
    if 'row' in target:
        labels = [w for w in widgets if w['mapped'] and w['type']=='Label' and w.get('text')==target['row']]
        labels = [w for w in labels if 'row-name' in w.get('classes',[])] or labels
        if len(labels)!=1:
            raise ValueError('Row selector must match exactly once: '+target['row'])
        def distance(widget):
            common = 0
            for a,b in zip(labels[0]['path'].replace(':','.').split('.'), widget['path'].replace(':','.').split('.')):
                if a!=b:
                    break
                common += 1
            return common
        ordered = sorted(candidates,key=distance,reverse=True)
        if ordered and (len(ordered)==1 or distance(ordered[0])>distance(ordered[1])):
            candidates = ordered[:1]
        else:
            candidates = []
    if len(candidates)!=1:
        raise ValueError('Control selector must match exactly once: '+str(target))
    return candidates[0]
