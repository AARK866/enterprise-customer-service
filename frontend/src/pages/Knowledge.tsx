import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Form, Input, Modal, Select, Space, Switch, Table, Tag, Typography, message } from 'antd';
import { api, headers } from '../api/client';

type Role = 'admin' | 'agent' | 'customer';
type Status = 'draft' | 'active' | 'inactive';
type Document = {
  id: string; document_key: string; title: string; category: string; product_type: string;
  version: string; status: Status; effective_from: string; content: string; keywords: string[];
  source_name: string | null; content_sha256: string; chunk_count: number;
};
type ImportForm = {
  document_key: string; title: string; category: string; product_type: string; version: string;
  effective_from: string; content: string; keywords_text?: string; source_name?: string;
};
type Chunk = {id:string;knowledge_id:string;chunk_index:number;start_offset:number;end_offset:number;
  content:string;content_sha256:string;algorithm_version:string};
type SearchMode = 'hybrid' | 'bm25' | 'tfidf' | 'semantic' | 'semantic_hybrid';
type EmbeddingStatus = {knowledge_id:string;provider:string;model:string;dimensions:number;chunk_count:number;
  indexed_chunks:number;searchable_chunks:number;status:'disabled'|'missing'|'partial'|'ready';built_chunks?:number};
type RetrievalMeta = {requested_mode:SearchMode;effective_mode:SearchMode;eligible_chunks:number;indexed_chunks:number|null;searchable_chunks:number|null;
  provider:string|null;model:string|null;fallback_reason:string|null;min_similarity?:number;
  rerank_enabled:boolean;candidate_count:number;candidate_limit_per_channel:number|null;
  filtered_low_relevance:number;deduplicated:number;returned_chunks:number;min_evidence_strength:number|null};
type ContextFragment = {id:string;document_key:string;title:string;version:string;chunk_id:string;chunk_index:number;
  start_offset:number;end_offset:number;content:string};
type EvidenceContext = {items:ContextFragment[];budget_chars:number;used_chars:number;source_chunks:number;
  fragment_count:number;overlap_removed_chars:number;omitted_chunks:number;budget_skipped_chunks:number;max_source_chunks:number};
const embeddingStatusLabels:Record<EmbeddingStatus['status'],string>={disabled:'已禁用',missing:'未构建',partial:'部分构建',ready:'已缓存'};
const fallbackLabels:Record<string,string>={
  EMBEDDING_DISABLED:'向量服务已禁用',EMBEDDING_CONFIG_INVALID:'向量模型配置无效',
  EMBEDDING_INDEX_MISSING:'没有可用向量缓存',EMBEDDING_QUERY_UNSUPPORTED:'模拟模型未识别查询概念',
  EMBEDDING_PROVIDER_UNAVAILABLE:'向量服务不可用',EMBEDDING_INVALID_RESPONSE:'向量服务返回数据不合法',
};
type TermDetail = {term:string;tf:number;df:number;idf:number;bm25_contribution:number};
type SearchResult = Omit<Document,'chunk_count'> & {
  chunk_id:string;chunk_index:number;start_offset:number;end_offset:number;
  bm25_score:number;tfidf_score:number;rrf_score:number;rerank_score:number;
  bm25_rank:number|null;tfidf_rank:number|null;ranking_mode:SearchMode;corpus_size:number;
  semantic_score?:number|null;semantic_rank?:number|null;semantic_rrf_score?:number;
  evidence_score?:number;evidence_rank?:number;initial_rank?:number;initial_score?:number;
  query_coverage?:number;phrase_match?:boolean;evidence_strength?:number;
  avg_chunk_tokens:number;matched_term_count:number;matched_terms:string[];term_details:TermDetail[];
};
const searchModes:Record<SearchMode,string>={hybrid:'混合 RRF',bm25:'BM25',tfidf:'TF-IDF 余弦',semantic:'语义向量',semantic_hybrid:'词项 + 语义融合'};
const roles: Record<Role,{id:string; name:string}> = {
  admin:{id:'knowledge-admin-demo',name:'知识库管理员'},
  agent:{id:'support-agent',name:'客服（只读）'},
  customer:{id:'U1001',name:'客户（仅有效知识）'},
};
const statusLabels: Record<Status,string> = {draft:'草稿',active:'已发布',inactive:'已停用'};
const statusColors: Record<Status,string> = {draft:'warning',active:'success',inactive:'default'};
const today = () => new Date().toISOString().slice(0,10);
const slugRule = /^[a-z0-9][a-z0-9_-]*$/;
const errorText = (error:any) => {
  const detail=error?.response?.data?.detail;
  const labels:Record<string,string>= {
    KNOWLEDGE_VERSION_EXISTS:'该文档版本已存在，请填写新版本号。',
    KNOWLEDGE_DOCUMENT_SCOPE_IMMUTABLE:'同一文档的分类和产品范围不能修改。',
    KNOWLEDGE_NOT_EFFECTIVE_YET:'尚未到生效日期，不能发布。',
    KNOWLEDGE_STATUS_CONFLICT:'状态已改变，请刷新后重试。',
    KNOWLEDGE_OLDER_EFFECTIVE_DATE:'不能用更早生效的版本覆盖当前有效版本。',
    KNOWLEDGE_CHUNKS_NOT_READY:'切片不完整，请先重建切片。',
    EMBEDDING_SOURCE_CHANGED:'切片构建期间发生变化，请刷新后重试。',
    EMBEDDING_EXTERNAL_CONFIRMATION_REQUIRED:'请确认允许向配置的模型发送正文。',
    ...fallbackLabels,
    KNOWLEDGE_ADMIN_REQUIRED:'当前角色没有管理权限。',
  };
  return typeof detail==='string' ? (labels[detail]||detail) : '操作失败，请检查输入或服务状态。';
};

export default function Knowledge() {
  const [role,setRole]=useState<Role>('admin');
  const [rows,setRows]=useState<Document[]>([]);
  const [status,setStatus]=useState<Status>();
  const [page,setPage]=useState(0);
  const [loading,setLoading]=useState(true);
  const [error,setError]=useState('');
  const [revision,setRevision]=useState(0);
  const [importOpen,setImportOpen]=useState(false);
  const [form]=Form.useForm<ImportForm>();
  const [reading,setReading]=useState(false);
  const [saving,setSaving]=useState(false);
  const [transition,setTransition]=useState<{row:Document;status:Status}|null>(null);
  const [reason,setReason]=useState('');
  const [chunkDoc,setChunkDoc]=useState<Document|null>(null);
  const [chunks,setChunks]=useState<Chunk[]>([]);
  const [chunkLoading,setChunkLoading]=useState(false);
  const [chunkError,setChunkError]=useState('');
  const [chunkReason,setChunkReason]=useState('');
  const [chunkRevision,setChunkRevision]=useState(0);
  const [reindexing,setReindexing]=useState(false);
  const [embeddingInfo,setEmbeddingInfo]=useState<EmbeddingStatus|null>(null);
  const [embeddingError,setEmbeddingError]=useState('');
  const [embeddingBusy,setEmbeddingBusy]=useState(false);
  const [embeddingReason,setEmbeddingReason]=useState('');
  const [retrievalMeta,setRetrievalMeta]=useState<RetrievalMeta|null>(null);
  const [evidenceContext,setEvidenceContext]=useState<EvidenceContext|null>(null);
  const [rerankEnabled,setRerankEnabled]=useState(true);
  const [query,setQuery]=useState('电子发票怎么开？');
  const [searchMode,setSearchMode]=useState<SearchMode>('hybrid');
  const [searchCategory,setSearchCategory]=useState('');
  const [productType,setProductType]=useState('');
  const [results,setResults]=useState<SearchResult[]|null>(null);
  const [searching,setSearching]=useState(false);
  const searchGeneration=useRef(0);
  const searchAbort=useRef<AbortController|null>(null);
  const size=30;
  const identity=roles[role];

  useEffect(()=>{
    const controller=new AbortController();
    setRows([]);setError('');setLoading(true);
    api.get<Document[]>('/knowledge',{headers:headers(identity.id,role),
      params:{status,limit:size,offset:page*size},signal:controller.signal})
      .then(r=>{if(!controller.signal.aborted)setRows(r.data);})
      .catch(e=>{if(!controller.signal.aborted)setError(errorText(e));})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return ()=>controller.abort();
  },[role,identity.id,status,page,revision]);

  useEffect(()=>()=>{searchAbort.current?.abort();searchGeneration.current++;},[]);

  useEffect(()=>{
    if(!chunkDoc)return;
    const controller=new AbortController();
    setChunkLoading(true);setChunks([]);setChunkError('');setEmbeddingInfo(null);setEmbeddingError('');
    api.get<{items:Chunk[]}>(`/knowledge/${encodeURIComponent(chunkDoc.id)}/chunks`,
      {headers:headers(identity.id,role),signal:controller.signal})
      .then(r=>{if(!controller.signal.aborted)setChunks(r.data.items);})
      .catch(e=>{if(!controller.signal.aborted)setChunkError(errorText(e));})
      .finally(()=>{if(!controller.signal.aborted)setChunkLoading(false);});
    api.get<EmbeddingStatus>(`/knowledge/${encodeURIComponent(chunkDoc.id)}/embeddings`,
      {headers:headers(identity.id,role),signal:controller.signal})
      .then(r=>{if(!controller.signal.aborted)setEmbeddingInfo(r.data);})
      .catch(e=>{if(!controller.signal.aborted)setEmbeddingError(errorText(e));});
    return ()=>controller.abort();
  },[chunkDoc,role,identity.id,chunkRevision]);

  function openChunks(row:Document){
    setChunks([]);setChunkError('');setChunkLoading(true);setChunkReason('');setEmbeddingReason('');setEmbeddingInfo(null);setEmbeddingError('');setChunkDoc(row);
  }

  async function reindex(){
    if(!chunkDoc||role!=='admin'||!chunkReason.trim()||reindexing)return;
    setReindexing(true);
    try{
      const r=await api.post(`/knowledge/${encodeURIComponent(chunkDoc.id)}/reindex`,
        {reason:chunkReason.trim()},{headers:headers(identity.id,role)});
      message.success(r.data.changed?`已重建 ${r.data.chunk_count} 个切片`:'切片已完整，无需重复重建');
      setChunkReason('');setChunkRevision(v=>v+1);setRevision(v=>v+1);invalidateSearch();
    }catch(e:any){message.error(errorText(e));}
    finally{setReindexing(false);}
  }

  async function buildEmbeddings(force:boolean,confirmExternal:boolean){
    if(!chunkDoc||role!=='admin'||!embeddingReason.trim()||embeddingBusy||reindexing)return;
    setEmbeddingBusy(true);
    try{
      const r=await api.post<EmbeddingStatus>(`/knowledge/${encodeURIComponent(chunkDoc.id)}/embeddings`,
        {reason:embeddingReason.trim(),force,confirm_external:confirmExternal},{headers:headers(identity.id,role)});
      setEmbeddingInfo(r.data);setEmbeddingReason('');invalidateSearch();
      message.success(r.data.built_chunks?`已构建 ${r.data.built_chunks} 个向量`:'已有完整的当前模型缓存');
    }catch(e:any){message.error(errorText(e));}
    finally{setEmbeddingBusy(false);}
  }

  function requestEmbedding(force:boolean){
    if(embeddingInfo?.provider==='openai_compatible'){
      Modal.confirm({title:'确认构建外部模型向量',content:'将本次待构建切片的正文发送给服务器配置的 Embedding 服务。请确认已获得授权。',
        okText:'确认构建',cancelText:'取消',onOk:()=>buildEmbeddings(force,true)});
    }else void buildEmbeddings(force,false);
  }

  function invalidateSearch(){
    searchGeneration.current++;searchAbort.current?.abort();setResults(null);setRetrievalMeta(null);setEvidenceContext(null);setSearching(false);
  }

  function openImport(row?:Document){
    form.resetFields();
    form.setFieldsValue(row ? {
      document_key:row.document_key,title:row.title,category:row.category,product_type:row.product_type,
      version:'',effective_from:today(),content:row.content,keywords_text:row.keywords.join('，'),source_name:undefined,
    } : {product_type:'all',effective_from:today()});
    setImportOpen(true);
  }

  async function readFile(file:File|undefined){
    if(!file)return;
    if(!/\.(txt|md)$/i.test(file.name)||file.size>100000){
      message.error('请选择 100 KB 以内的 UTF-8 TXT 或 Markdown 文件。');return;
    }
    setReading(true);
    try{
      const content=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
      if(!content.trim()||[...content].length>20000)throw new Error('内容为空或超过 20000 字符');
      form.setFieldsValue({content,source_name:file.name});
      if(!form.getFieldValue('title'))form.setFieldValue('title',file.name.replace(/\.[^.]+$/,''));
      message.success('文本已载入，请检查后保存草稿。');
    }catch{message.error('无法读取有效 UTF-8 文本，或内容超过 20000 字符。');}
    finally{setReading(false);}
  }

  async function submit(values:ImportForm){
    setSaving(true);
    try{
      const {keywords_text,...body}=values;
      await api.post('/knowledge',{...body,source_name:body.source_name||null,
        keywords:(keywords_text||'').split(/[,，;；\n]/).map(x=>x.trim()).filter(Boolean)},
        {headers:headers(identity.id,role)});
      message.success('草稿已保存，发布后才可检索。');setImportOpen(false);
      setStatus('draft');setPage(0);setRevision(v=>v+1);invalidateSearch();
    }catch(e:any){message.error(errorText(e));}
    finally{setSaving(false);}
  }

  function requestStatus(row:Document,target:Status){
    setReason('');setTransition({row,status:target});
  }

  async function changeStatus(){
    if(!transition||!reason.trim()||saving)return;
    setSaving(true);
    try{
      const r=await api.patch(`/knowledge/${encodeURIComponent(transition.row.id)}/status`,
        {expected_status:transition.row.status,status:transition.status,reason:reason.trim()},
        {headers:headers(identity.id,role)});
      message.success(transition.status==='active'?`发布成功，停用旧版本 ${r.data.retired_ids.length} 条`:'已停用');
      setTransition(null);setPage(0);setStatus(undefined);setRevision(v=>v+1);invalidateSearch();
    }catch(e:any){message.error(errorText(e));if(e?.response?.status===409){setTransition(null);setRevision(v=>v+1);}}
    finally{setSaving(false);}
  }

  async function search(){
    if(!query.trim())return;
    searchAbort.current?.abort();
    const controller=new AbortController();searchAbort.current=controller;
    const generation=++searchGeneration.current;
    setSearching(true);setResults(null);setRetrievalMeta(null);setEvidenceContext(null);
    try{
      const r=await api.get<{items:SearchResult[];retrieval:RetrievalMeta;context:EvidenceContext}>('/knowledge/search',{
        headers:headers(identity.id,role),signal:controller.signal,
        params:{q:query.trim(),category:searchCategory.trim()||undefined,product_type:productType.trim()||undefined,top_n:5,mode:searchMode,rerank:rerankEnabled},
      });
      if(generation===searchGeneration.current){setResults(r.data.items);setRetrievalMeta(r.data.retrieval);setEvidenceContext(r.data.context);}
    }catch(e:any){if(generation===searchGeneration.current)message.error(errorText(e));}
    finally{if(generation===searchGeneration.current)setSearching(false);}
  }

  return <Space direction="vertical" size={16} style={{width:'100%'}}>
    <Space wrap style={{width:'100%',justifyContent:'space-between'}}>
      <Typography.Title level={3} style={{margin:0}}>Knowledge Center / 知识库</Typography.Title>
      <Space>
        <Select<Role> value={role} style={{width:180}} disabled={saving||importOpen||!!transition||!!chunkDoc}
          options={Object.entries(roles).map(([value,x])=>({value:value as Role,label:x.name}))}
          onChange={value=>{invalidateSearch();setRows([]);setRole(value);setStatus(undefined);setPage(0);}}/>
        <Button onClick={()=>setRevision(v=>v+1)} loading={loading}>刷新</Button>
        {role==='admin'&&<Button type="primary" disabled={loading} onClick={()=>openImport()}>导入知识</Button>}
      </Space>
    </Space>
    <Alert type="info" showIcon message="演示权限：管理员可以导入、发布、停用、重建切片和构建向量；客服可看版本历史，客户只看已发布且生效的内容。文档按租户隔离。"/>
    {error&&<Alert type="error" message={error} showIcon/>}
    <Card title="知识版本" extra={role!=='customer'&&<Select<Status> value={status} allowClear placeholder="全部状态" style={{width:130}}
      options={(['draft','active','inactive'] as Status[]).map(value=>({value,label:statusLabels[value]}))}
      onChange={value=>{setStatus(value);setPage(0);}}/>}>
      <Table<Document> rowKey="id" loading={loading} dataSource={rows} pagination={false} scroll={{x:1250}}
        expandable={{expandedRowRender:r=><Space direction="vertical" style={{width:'100%'}}>
          <Typography.Text>文档标识：{r.document_key} · 来源：{r.source_name||'文本录入'}</Typography.Text>
          <Typography.Text>关键词：{r.keywords.join('、')||'—'}</Typography.Text>
          <pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere',maxHeight:350,overflow:'auto'}}>{r.content}</pre>
          <Typography.Text type="secondary" style={{overflowWrap:'anywhere'}}>SHA-256: {r.content_sha256}</Typography.Text>
        </Space>}}
        columns={[
          {title:'标题',dataIndex:'title',width:220,ellipsis:true},{title:'文档标识',dataIndex:'document_key',width:180,ellipsis:true},
          {title:'分类',dataIndex:'category'},{title:'产品',dataIndex:'product_type'},
          {title:'版本',dataIndex:'version'},{title:'状态',dataIndex:'status',render:(v:Status)=><Tag color={statusColors[v]}>{statusLabels[v]||v}</Tag>},
          {title:'生效日期（UTC）',dataIndex:'effective_from'},
          {title:'切片',dataIndex:'chunk_count',width:115,render:(n:number,r:Document)=>
            <Button size="small" onClick={()=>openChunks(r)}>查看（{n}）</Button>},
          ...(role==='admin'?[{title:'操作',width:220,render:(_:unknown,r:Document)=><Space wrap>
            {r.status==='draft'&&<Button size="small" type="primary" onClick={()=>requestStatus(r,'active')}>发布</Button>}
            {r.status!=='inactive'&&<Button size="small" danger onClick={()=>requestStatus(r,'inactive')}>停用</Button>}
            <Button size="small" onClick={()=>openImport(r)}>新版本</Button>
          </Space>}]:[]),
        ]}/>
      <Space style={{marginTop:12}}>
        <Button disabled={!page||loading} onClick={()=>setPage(p=>p-1)}>上一页</Button>
        <Typography.Text>第 {page+1} 页</Typography.Text>
        <Button disabled={rows.length<size||loading} onClick={()=>setPage(p=>p+1)}>下一页</Button>
      </Space>
    </Card>
    <Card title="段落级混合检索">
      <Space direction="vertical" style={{width:'100%'}}>
        <Input.Search value={query} onChange={e=>{setQuery(e.target.value);invalidateSearch();}} enterButton="检索" onSearch={()=>void search()}
          placeholder="输入客户问题" loading={searching} maxLength={2000}/>
        <Space wrap>
          <Input value={searchCategory} onChange={e=>{setSearchCategory(e.target.value);invalidateSearch();}} placeholder="分类（可选，如 invoice）"/>
          <Input value={productType} onChange={e=>{setProductType(e.target.value);invalidateSearch();}} placeholder="产品（可选，如 electronics）"/>
          <Select<SearchMode> value={searchMode} style={{width:190}} aria-label="检索排序模式"
            options={Object.entries(searchModes).map(([value,label])=>({value:value as SearchMode,label}))}
            onChange={value=>{setSearchMode(value);invalidateSearch();}}/>
          <Space><Switch checked={rerankEnabled} aria-label="二次排序与证据筛选"
            onChange={checked=>{setRerankEnabled(checked);invalidateSearch();}}/>二次排序与去重</Space>
        </Space>
        {(searchMode==='semantic'||searchMode==='semantic_hybrid')&&<Typography.Text type="secondary">
          语义模式使用已构建的向量；若配置外部模型，查询文本将发送给该模型服务。
        </Typography.Text>}
        {retrievalMeta?.fallback_reason&&<Alert type="warning" showIcon
          message={`${fallbackLabels[retrievalMeta.fallback_reason]||retrievalMeta.fallback_reason}，已降级到 BM25 + TF-IDF。`}/>}
        {retrievalMeta?.indexed_chunks!=null&&<Typography.Text type="secondary">
          {retrievalMeta.provider==='mock'?'本地概念模拟（非训练模型）':retrievalMeta.model} · 向量缓存 {retrievalMeta.indexed_chunks}/{retrievalMeta.eligible_chunks} · 可匹配 {retrievalMeta.searchable_chunks} · 相似度阈值 {retrievalMeta.min_similarity}
          {retrievalMeta.indexed_chunks<retrievalMeta.eligible_chunks?' · 部分切片尚无向量':''}
        </Typography.Text>}
        {retrievalMeta?.rerank_enabled&&<Card size="small" title="证据筛选结果">
          <Space wrap size={16}>
            <Typography.Text>候选 <strong>{retrievalMeta.candidate_count}</strong></Typography.Text>
            <Typography.Text>低相关过滤 <strong>{retrievalMeta.filtered_low_relevance}</strong></Typography.Text>
            <Typography.Text>去重 <strong>{retrievalMeta.deduplicated}</strong></Typography.Text>
            <Typography.Text>最终返回 <strong>{retrievalMeta.returned_chunks}</strong></Typography.Text>
          </Space>
          <div><Typography.Text type="secondary">每路候选上限 {retrievalMeta.candidate_limit_per_channel} · 最低证据强度 {retrievalMeta.min_evidence_strength}</Typography.Text></div>
        </Card>}
        {results?.length===0&&<Alert type="warning" message="未找到匹配且有效的知识。"/>}
        {results&&results.length>0&&<Typography.Text type="secondary">
          评分语料：{results[0].corpus_size} 个有效切片 · 当前排序：{searchModes[results[0].ranking_mode]}
        </Typography.Text>}
        {results?.map((r,i)=><Card size="small" key={r.chunk_id} title={`#${i+1} ${r.title}`}>
          <Space wrap><Tag color="green">{r.version}</Tag><Tag>{r.category}</Tag><Tag color="blue">Chunk {r.chunk_index+1}</Tag>
            <Typography.Text type="secondary">字符 [{r.start_offset}, {r.end_offset})</Typography.Text></Space>
          <Space wrap size={16} style={{display:'flex',marginTop:12}}>
            <Typography.Text>BM25 <strong>{r.bm25_score.toFixed(4)}</strong>（{r.bm25_rank==null?"—":`#${r.bm25_rank}`}）</Typography.Text>
            <Typography.Text>TF-IDF 余弦 <strong>{r.tfidf_score.toFixed(4)}</strong>（{r.tfidf_rank==null?"—":`#${r.tfidf_rank}`}）</Typography.Text>
            <Typography.Text>词项 RRF <strong>{r.rrf_score.toFixed(6)}</strong></Typography.Text>
            {r.semantic_score!=null&&<Typography.Text>语义余弦 <strong>{r.semantic_score.toFixed(4)}</strong>（#{r.semantic_rank}）</Typography.Text>}
            {r.semantic_rrf_score!=null&&<Typography.Text>双路融合 RRF <strong>{r.semantic_rrf_score.toFixed(6)}</strong></Typography.Text>}
          </Space>
          {r.evidence_score!=null&&<Space wrap size={16} style={{display:'flex',marginTop:8}}>
            <Tag color="geekblue">证据分 {r.evidence_score.toFixed(4)}</Tag>
            <Typography.Text>初检 #{r.initial_rank} → 最终 #{r.evidence_rank}</Typography.Text>
            <Typography.Text>词覆盖率 {((r.query_coverage??0)*100).toFixed(1)}%</Typography.Text>
            {r.phrase_match&&<Tag color="green">完整短语命中</Tag>}
          </Space>}
          <Space wrap style={{display:'flex',marginTop:8}}>
            <Typography.Text type="secondary">命中词（{r.matched_term_count}）</Typography.Text>
            {r.matched_terms.map(term=><Tag key={term}>{term}</Tag>)}
            {r.matched_term_count>r.matched_terms.length&&<Typography.Text type="secondary">仅显示贡献最大的 20 项</Typography.Text>}
          </Space>
          <div style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere',maxHeight:250,overflow:'auto',marginTop:12}}>{r.content}</div>
          <details style={{marginTop:12}}>
            <summary style={{cursor:'pointer'}}>BM25 得分解释</summary>
            <Typography.Text type="secondary">平均每个切片 {r.avg_chunk_tokens.toFixed(1)} 个词项；TF-IDF 为本地稀疏词项向量，非 Embedding。</Typography.Text>
            <Table<TermDetail> style={{marginTop:8}} rowKey="term" dataSource={r.term_details} size="small" pagination={false}
              columns={[
                {title:'命中词',dataIndex:'term'},
                {title:'词频 TF',dataIndex:'tf'},
                {title:'切片频率 DF',dataIndex:'df'},
                {title:'IDF',dataIndex:'idf',render:(v:number)=>v.toFixed(4)},
                {title:'BM25 贡献',dataIndex:'bm25_contribution',render:(v:number)=>v.toFixed(4)},
              ]}/>
          </details>
        </Card>)}
        {evidenceContext&&<Card size="small" title="Agent 知识上下文预览">
          <Typography.Text>正文 {evidenceContext.used_chars}/{evidenceContext.budget_chars} 字符 · 来源 {evidenceContext.source_chunks}/{evidenceContext.max_source_chunks} 个 · {evidenceContext.fragment_count} 个片段</Typography.Text>
          <div><Typography.Text type="secondary">移除重复/重叠 {evidenceContext.overlap_removed_chars} 字符 · 跳过 {evidenceContext.omitted_chunks} 个来源（其中预算不足 {evidenceContext.budget_skipped_chunks} 个）</Typography.Text></div>
          <details style={{marginTop:12}}>
            <summary style={{cursor:'pointer'}}>查看实际证据正文与引用</summary>
            {evidenceContext.items.length===0&&<Typography.Text type="secondary">没有可组装的知识证据。</Typography.Text>}
            {evidenceContext.items.map(f=><div key={`${f.chunk_id}:${f.start_offset}`} style={{borderTop:'1px solid #eee',padding:'10px 0'}}>
              <Typography.Text strong>{f.title} · {f.version} · Chunk {f.chunk_index+1}</Typography.Text>
              <div><Typography.Text type="secondary">字符 [{f.start_offset}, {f.end_offset})</Typography.Text></div>
              <div style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{f.content}</div>
            </div>)}
          </details>
        </Card>}
      </Space>
    </Card>
    <Modal title={chunkDoc?`文档切片 · ${chunkDoc.title} · ${chunkDoc.version}`:'文档切片'}
      open={!!chunkDoc} width={850} footer={<Button disabled={reindexing||embeddingBusy} onClick={()=>setChunkDoc(null)}>关闭</Button>}
      onCancel={()=>{if(!reindexing&&!embeddingBusy)setChunkDoc(null);}}>
      <Space direction="vertical" style={{width:'100%'}}>
        <Typography.Text type="secondary">每段最多 500 个 Unicode 字符，相邻段重叠 80 个字符；位置从 0 开始，结束位置不包含。</Typography.Text>
        {chunkError&&<Alert type="error" showIcon message={chunkError}/>}
        {role==='admin'&&<Space.Compact style={{width:'100%'}}>
          <Input placeholder="填写重建原因" maxLength={500} value={chunkReason}
            onChange={e=>setChunkReason(e.target.value)} disabled={reindexing||embeddingBusy}/>
          <Button loading={reindexing} disabled={!chunkReason.trim()||chunkLoading||embeddingBusy} onClick={()=>void reindex()}>重建切片</Button>
        </Space.Compact>}
        <Card size="small" title="向量索引">
          {embeddingError&&<Alert type="error" message={embeddingError} showIcon/>}
          {embeddingInfo?<Space direction="vertical" style={{width:'100%'}}>
            <Space wrap>
              <Tag color={embeddingInfo.status==='ready'?'green':'default'}>{embeddingStatusLabels[embeddingInfo.status]}</Tag>
              <Typography.Text>{embeddingInfo.indexed_chunks}/{embeddingInfo.chunk_count} 已缓存 · {embeddingInfo.searchable_chunks} 可匹配 · {embeddingInfo.dimensions} 维</Typography.Text>
            </Space>
            <Typography.Text type="secondary">{embeddingInfo.provider==='mock'?'本地概念模拟（非训练模型）':embeddingInfo.model||'向量服务已禁用'}</Typography.Text>
            {role==='admin'&&embeddingInfo.status!=='disabled'&&<>
              <Input value={embeddingReason} maxLength={500} placeholder="填写向量构建原因" disabled={embeddingBusy||reindexing}
                onChange={e=>setEmbeddingReason(e.target.value)}/>
              <Space>
                <Button type="primary" loading={embeddingBusy} disabled={!embeddingReason.trim()||reindexing||chunkLoading}
                  onClick={()=>requestEmbedding(false)}>构建缺失向量</Button>
                <Button disabled={embeddingBusy||!embeddingReason.trim()||reindexing||chunkLoading}
                  onClick={()=>requestEmbedding(true)}>全部重算</Button>
              </Space>
            </>}
          </Space>:!embeddingError&&<Typography.Text type="secondary">正在读取向量状态…</Typography.Text>}
        </Card>
        <Table<Chunk> rowKey="id" loading={chunkLoading||reindexing} size="small" dataSource={chunks}
          pagination={{pageSize:8,showSizeChanger:false}} columns={[
            {title:'编号',dataIndex:'chunk_index',width:75,render:(n:number)=>n+1},
            {title:'字符范围',width:120,render:(_:unknown,r:Chunk)=>`[${r.start_offset}, ${r.end_offset})`},
            {title:'正文',dataIndex:'content',render:(v:string)=>
              <div style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere',maxHeight:160,overflow:'auto'}}>{v}</div>},
          ]} expandable={{expandedRowRender:r=><Space direction="vertical" style={{width:'100%',overflowWrap:'anywhere'}}>
            <Typography.Text>Chunk ID: {r.id}</Typography.Text>
            <Typography.Text>算法: {r.algorithm_version}</Typography.Text>
            <Typography.Text type="secondary">SHA-256: {r.content_sha256}</Typography.Text>
          </Space>}}/>
      </Space>
    </Modal>
    <Modal title="导入知识草稿" forceRender open={importOpen} width={720} onCancel={()=>{if(!saving&&!reading)setImportOpen(false);}}
      onOk={()=>form.submit()} confirmLoading={saving} okButtonProps={{disabled:reading}}>
      <Form form={form} layout="vertical" onFinish={submit} disabled={saving||reading}>
        <Form.Item label="本地 UTF-8 文本文件（可选）">
          <input type="file" accept=".txt,.md,text/plain,text/markdown" disabled={saving||reading}
            onChange={e=>{const file=e.target.files?.[0];e.target.value='';void readFile(file);}}/>
        </Form.Item>
        <Form.Item name="source_name" hidden><Input/></Form.Item>
        <Form.Item name="document_key" label="文档标识（同一文档的版本使用同一标识）" rules={[{required:true,pattern:slugRule,max:80}]}>
          <Input placeholder="例如 electronic-invoice-guide"/>
        </Form.Item>
        <Form.Item name="title" label="标题" rules={[{required:true,max:160}]}><Input/></Form.Item>
        <Space wrap>
          <Form.Item name="category" label="分类" rules={[{required:true,pattern:slugRule,max:80}]}><Input placeholder="invoice"/></Form.Item>
          <Form.Item name="product_type" label="产品范围" rules={[{required:true,pattern:slugRule,max:80}]}><Input placeholder="all"/></Form.Item>
          <Form.Item name="version" label="版本号" rules={[{required:true,max:40,pattern:/^[A-Za-z0-9][A-Za-z0-9._-]*$/}]}><Input placeholder="2026-v2"/></Form.Item>
          <Form.Item name="effective_from" label="生效日期 UTC" rules={[{required:true}]}><Input type="date"/></Form.Item>
        </Space>
        <Form.Item name="keywords_text" label="关键词（逗号或换行分隔）"><Input placeholder="电子发票，税号"/></Form.Item>
        <Form.Item name="content" label="知识正文" rules={[{required:true,max:20000,whitespace:true}]}>
          <Input.TextArea rows={8} showCount maxLength={20000} placeholder="粘贴或导入纯文本"/>
        </Form.Item>
      </Form>
    </Modal>
    <Modal title={transition?.status==='active'?'发布知识版本':'停用知识版本'} open={!!transition}
      onCancel={()=>{if(!saving)setTransition(null);}} onOk={()=>void changeStatus()} confirmLoading={saving}
      okButtonProps={{disabled:!reason.trim(),danger:transition?.status==='inactive'}}>
      <Space direction="vertical" style={{width:'100%'}}>
        <Typography.Text>{transition?.row.title} · {transition?.row.version}</Typography.Text>
        {transition?.status==='active'&&<Alert type="warning" message="发布后将自动停用该文档的其他已发布版本。"/>}
        <Input.TextArea value={reason} onChange={e=>setReason(e.target.value)} rows={3} maxLength={500} showCount
          placeholder="填写变更原因（必填）" disabled={saving}/>
      </Space>
    </Modal>
  </Space>;
}
