"""014 frozen oracle. Manual labels, no use of the scanner or inspect.bind.
Matrix order: 00,01,10,11. 1 binds, 0 fails, ? unknown.
All cases use catalog.rates.quote -> checkout.cart.total unless overridden.
"""
CASES = [
    # id, old params, new params, old arguments, new arguments, matrix, attribution
    ('rename','x, tag=None','x, code=None','1,tag=2','2,tag=3','1100','provider'),
    ('together','x, tag=None','x','1','1,tag=2','1110','combination'),
    ('new_required','x','x, y','1','2','1100','provider'),
    ('kw_required','x','x, *, scale','1','2','1100','provider'),
    ('pos_count','x, y=1','x','1,2','2,3','1100','provider'),
    ('duplicate','x, y=1','x, y=1','1','1,x=2','1010','caller'),
    ('existing','x','x, z=0','1,bad=2','2,bad=3','0000','baseline'),
    ('removed_named','*, hue, size=1','*, hue','hue=2,size=3','hue=3,size=1','1100','provider'),
    ('paired','x, tag=None','x, code=None','1,tag=2','1,code=2','1001','needs_new'),
    ('positional','x, tag=None','x, code=None','1,2','2,3','1111','compatible'),
    ('optional','x','x,y=None','1','2','1111','compatible'),
    ('keyword','x,*,step','x,*,step=2','1,step=2','2,step=3','1111','compatible'),
    ('order','a,b','b,a','1,2','a=1,b=2','1111','compatible'),
    ('default','x=1','x=5','','','1111','compatible'),
    ('removed_required','x,y','x','1,2','2','1001','needs_new'),
    ('body','x','x','1','2','1111','compatible'),
]
# One target call in each. Explicit omissions must not become green results.
UNKNOWN = [
    ('spread','x','*items',''),
    ('mapping','x','**values',''),
    ('variadic','*args','1',''),
    ('kwargs','**kw','x=1',''),
    ('posonly','x, /','1',''),
    ('shadow','x','1','    q = other'),
    ('star_import','x','1','from catalog.rates import *'),
    ('decorated','x','1','@wrapper'),
]
# Hold back until the T-04 comparison. Same file name in different packages.
HOLDOUT = [
    ('copper','n, ink=None','n','1','1,ink=2','1110','combination'),
    ('linen','n','n, scale=2','bad=1','bad=3','0000','baseline'),
    ('paper','n, scale=None','n, size=None','1,scale=2','1,size=2','1001','needs_new'),
    ('wood','n, scale=None','n, size=None','1,2','2,3','1111','compatible'),
]
