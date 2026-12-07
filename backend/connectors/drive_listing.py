"""Reject incomplete Drive enumeration rather than return unsafe prune inputs."""
MAX_FILES=10_000
MAX_PAGES=100


class DriveListingError(RuntimeError):
    pass


def collect_drive_files(request):
    files=[];tokens=set();ids=set();token=None
    for _ in range(MAX_PAGES):
        params={'q':"mimeType != 'application/vnd.google-apps.folder' and trashed = false",'spaces':'drive',
                'fields':'nextPageToken,incompleteSearch,files(id,name,mimeType,modifiedTime,owners(displayName),webViewLink)','pageSize':100}
        if token:params['pageToken']=token
        response=request('https://www.googleapis.com/drive/v3/files',params)
        page=response.get('files',[])
        if response.get('incompleteSearch') or not isinstance(page,list) or len(page)>100:
            raise DriveListingError('Drive listing incomplete.')
        for item in page:
            if not isinstance(item,dict) or not isinstance(item.get('id'),str) or not item['id'] or item['id'] in ids:
                raise DriveListingError('Invalid Drive listing.')
            clean={}
            for key,limit in (('id',1024),('name',4096),('mimeType',256),('modifiedTime',128),('webViewLink',4096)):
                if key in item:
                    if not isinstance(item[key],str) or len(item[key])>limit:raise DriveListingError('Invalid Drive metadata.')
                    clean[key]=item[key]
            owners=item.get('owners',[])
            if not isinstance(owners,list) or len(owners)>10:raise DriveListingError('Invalid Drive owners.')
            clean['owners']=[]
            for owner in owners:
                name=owner.get('displayName','') if isinstance(owner,dict) else None
                if not isinstance(name,str) or len(name)>256:raise DriveListingError('Invalid Drive owner.')
                clean['owners'].append({'displayName':name})
            ids.add(clean['id']);files.append(clean)
            if len(files)>MAX_FILES:raise DriveListingError('Drive listing budget exceeded.')
        token=response.get('nextPageToken','')
        if not isinstance(token,str):raise DriveListingError('Invalid Drive page token.')
        if token=='':return files
        if len(token)>4096 or token in tokens:raise DriveListingError('Drive page token repeated or invalid.')
        tokens.add(token)
    raise DriveListingError('Drive page budget exceeded.')
