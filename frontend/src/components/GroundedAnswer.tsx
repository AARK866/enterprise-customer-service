import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Space, Tag, Typography } from 'antd';
import { api, headers } from '../api/client';

type Citation = {id:string;document_key:string;title:string;version:string;effective_from:string;
  chunk_id:string;chunk_index:number;start_offset:number;end_offset:number};
type Source = Citation & {content:string};
type AnswerPart = {text:string;citation_index:number};
type GroundedResult = {answer:string;answer_status?:'answered'|'insufficient_evidence';
  citations:Citation[];answer_parts?:AnswerPart[];
  answer_generation?:{method:string;reason:string|null;candidate_count:number;blocked_fragments:number;model_attempted:boolean}};
type Check = {loading?:boolean;source?:Source;error?:string};
const methods:Record<string,string>={extractive:'本地证据组装',model_selection:'模型选择 · 服务端原文组装',
  extractive_fallback:'模型异常 · 本地降级',abstention:'证据不足'};
const reasons:Record<string,string>={
  NO_RELEVANT_EVIDENCE:'没有检索到有效证据',CONTEXT_EMPTY:'证据未能进入上下文预算',
  EVIDENCE_CHANGED:'引用版本已改变或无法核验',LOW_EVIDENCE_STRENGTH:'证据相关性不足',
  UNSAFE_EVIDENCE:'证据含可疑指令，已排除',MODEL_UNAVAILABLE:'回答模型不可用',
  MODEL_INVALID_SELECTION:'模型返回非法证据编号或格式',MODEL_ABSTAINED:'模型判断当前证据不足',
};

export default function GroundedAnswer({result,user}:{result:GroundedResult;user:string}) {
  const [checks,setChecks]=useState<Record<number,Check>>({});
  const controllers=useRef<Map<number,AbortController>>(new Map());
  useEffect(()=>()=>{
    controllers.current.forEach(controller=>controller.abort());
    controllers.current.clear();
  },[]);
  const generation=result.answer_generation;

  async function checkSource(index:number,citation:Citation) {
    controllers.current.get(index)?.abort();
    const controller=new AbortController();
    controllers.current.set(index,controller);
    setChecks(previous=>({...previous,[index]:{loading:true}}));
    try{
      const r=await api.get<Source>(`/knowledge/${encodeURIComponent(citation.id)}/citation`,{
        headers:headers(user),signal:controller.signal,
        params:{chunk_id:citation.chunk_id,start_offset:citation.start_offset,end_offset:citation.end_offset},
      });
      if(controller.signal.aborted)return;
      const expected=result.answer_parts?.find(p=>p.citation_index===index+1)?.text;
      if(expected!==undefined&&r.data.content!==expected){
        setChecks(previous=>({...previous,[index]:{error:'原文与回答片段不一致，请人工核实。'}}));
      }else setChecks(previous=>({...previous,[index]:{source:r.data}}));
    }catch(e:any){
      if(!controller.signal.aborted)setChecks(previous=>({...previous,[index]:{
        error:e?.response?.status===404?'引用已失效或无权查看，请重新查询。':'核验失败，请稍后重试。'}}));
    }finally{
      if(controllers.current.get(index)===controller)controllers.current.delete(index);
    }
  }
  return <Space direction="vertical" size={12} style={{width:'100%'}}>
    <Space wrap>
      <Tag color={result.answer_status==='insufficient_evidence'?'orange':'green'}>
        {methods[generation?.method||'extractive']||'知识问答'}
      </Tag>
      <Typography.Text type="secondary">{result.citations?.length||0} 条引用</Typography.Text>
    </Space>
    {generation?.reason&&<Alert showIcon type={result.answer_status==='insufficient_evidence'?'warning':'info'}
      message={reasons[generation.reason]||generation.reason}/>}
    {result.answer_parts?.length?result.answer_parts.map((part,i)=><div key={i}
      style={{padding:'8px 0',whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>
      {part.text} <Tag color="blue">[{part.citation_index}]</Tag>
    </div>):<Typography.Paragraph style={{whiteSpace:'pre-wrap'}}>{result.answer}</Typography.Paragraph>}
    {!!generation?.blocked_fragments&&<Typography.Text type="secondary">
      已排除 {generation.blocked_fragments} 个含可疑指令的证据片段。
    </Typography.Text>}
    {result.citations?.map((citation,index)=><Card key={`${citation.chunk_id}:${citation.start_offset}:${index}`}
      size="small" title={`[${index+1}] ${citation.title}`}>
      <Space direction="vertical" style={{width:'100%'}}>
        <Space wrap><Tag>{citation.version}</Tag><Tag>Chunk {citation.chunk_index+1}</Tag>
          <Typography.Text type="secondary">{citation.effective_from}</Typography.Text></Space>
        <Typography.Text type="secondary">原文字符 [{citation.start_offset}, {citation.end_offset})</Typography.Text>
        <Button size="small" loading={checks[index]?.loading} onClick={()=>void checkSource(index,citation)}>核验引用原文</Button>
        {checks[index]?.source&&<Alert type="success" showIcon message="引用原文核验通过"
          description={<div style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{checks[index].source?.content}</div>}/>}
        {checks[index]?.error&&<Alert type="warning" showIcon message={checks[index].error}/>}
      </Space>
    </Card>)}
  </Space>;
}
